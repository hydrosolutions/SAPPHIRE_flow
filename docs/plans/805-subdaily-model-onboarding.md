---
status: READY   # A10a-A10d and A5d are `status: READY` tasks (added 2026-12-16 after the first manual Track A run, set READY by the orchestrator the same day after two independent review rounds; A10e is `status: DRAFT`, conditional; the file-level status covers the READY scope above); A5c and A7 are re-gated on them. Track B (B0-B4) READY since 2026-12-12. Track A: READY for PRs A2a, A2b, A3, A8a (set by the orchestrator 2026-12-15) and, since 2026-12-16, A4a, A4b, A5a, A5c, A1, A6, A7 (see below) after the independent Track A review (final text commit 4dad7ec4a; D5 must be answered by the owner before A8a merges). A2a, A2b, A8a merged. D2/D3/D4/D5/D7 all decided yes 2026-12-15/16. After two further independent reviews (final reviewed text bdd18d482, 2026-12-16) set READY by the orchestrator 2026-12-16: A4a, A4b, A5a, A5c, A1, A6, A7, and, after the A2c/A5b/A9 review plus its diff-only re-read (final text after commit 3ceb3e3f9 plus three verbatim wording fixes), A2c, A5b, A9. A3 and A4a are merged
created: 2026-12-12
plan: 805
title: Run the sub-daily model `cmal_global_subdaily_PT` as an evaluation-only shadow model on the Swiss gauges
scope: Issue forecasts four times a day (00/06/12/18Z) for the 35 Swiss gauges with the multi-resolution checkpoint, store them, and let the Plan 804 scoreboard score them against BAFU. Evaluation only: no alerts, no review or publication, no user-facing display, no flood use. Not fine-tuning (806), not a general sub-daily capability for every model, not a dashboard, not Nepal.
depends_on: [802, 804]   # 802 supplies the discharge history; 804 reads the forecasts
blocks: [806, 800 M6]
related: [800, 807, 156, 153]
open_decisions: []   # D1 decided 2026-12-12 (Route B first); D2 and D3 are resolved for Track B below and stay open for A; D4/D5 apply to A only. Route A is NOT READY-scoped: only Track B (B0-B4) is covered by READY.   # see "Decisions for the owner"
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
| 6 | `services/operational_inputs.py:204, 481, 498, 906` (and `:408`, `:807-819`) | The `1 day`-only guards apply to radiation and Recap policies only; LEGACY aggregation is generic in `time_step` (`:250`) but sums partial buckets and has no phase (A4a). | A4 |
| 7 | `services/training_data.py` (`aligned_lookback_bounds`, `resample_to_time_step`, `floor_to_time_step`) | Generic in `time_step`, so the 10-minute store can be binned to 3 h and to days; verify with tests, no change expected. | A4 test |
| 8 | `flows/run_forecast_cycle.py:1117-1124, 2567-2575`, `_fetch_nwp_task` (`:1596`) | The cycle takes one `cycle_time` and is cron-scheduled four times a day (`0 */6 * * *`, `cli/register_deployments.py:163`); the run name is hourly (`forecast-%H`), so four runs per day are nameable. The NWP fetch and grid-staleness checks key on the cycle, not on the day. Whether the daily cycle can be run with a model filter four times a day without double-writing built in A5a/A5b. | A5 |
| 9 | `flows/operational_weather_prepare.py:167, 196`, `flows/operational_weather_horizon.py:169`, `types/operational_weather*.py` (`require_midnight`), `adapters/recap_operational.py:313` | The Plan 261 selected-weather machinery (Nepal/gateway route) is daily and midnight-only. **Not used for this model**; Swiss ICON runs through the older `_fetch_nwp_task` path. Do not extend it. | none |
| 10 | `types/daily_output.py:54`, `types/daily_evaluation.py:40`, `services/daily_forecast_*`, `services/evaluation_forecasts.py`, `config/evaluation_forecasts.py` | The daily-evaluation/one-shot stack hard-codes daily and the literal `cmal_small`. **Out of scope**; the sub-daily model must not enter it. | none |
| 11 | `config/deployment.py:172-186` (`phase if time_step == 1 day else 0`) | Time-grid phase for non-daily steps is already zero: no change. | none |
| 12 | Observation store | The live record is 10-minute; most Swiss gauges start 2026-08-29 (Plan 804 T1c), about 103 days, **shorter than the 210-day daily lookback**. Plan 802 history exists only as parquet files on the mini. | A6 |
| 13 | `forecasts` / `forecast_values` (`db/metadata.py:1238, 1393`) | `time_step_seconds` is stored per forecast; the natural key includes `issued_at`, so four issues a day do not collide. One row per member per valid time; evidence blobs are the large cost (mini: 142 GB, excluded from dumps). | A7 |
| 14 | Alerts and API | `AlertEligibility.NO_EVENT_INFORMATION` already suppresses alerting for a model (`flows/run_forecast_cycle.py:1274-1330`, `types/ids.py:64`; the `cmal_small`/`cmal_pool_pt` precedent at `_shim.py:957`). A new forecast is `RAW`; `GET /api/v1/forecasts` has no status filter, so RAW rows may be served. | A8 |
| 15 | `scripts/m3_core.py`, `m3_extract_inputs.py`, `m3_run_model.py` | Working reference for: past leg from the freshest earlier ICON cycles (stitched, at most 12 h lead), 3-hour binning (bin start t holds t+1h..t+3h), CET-day daily binning, 50 statics, daily past from MeteoSwiss reanalysis plus hourly discharge, dense quantile pooling. Reuse in `src/` (A4a) by COPYING the pure parts: Track B's live runner imports these scripts until switch-over; they are retired afterwards. | A4 |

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
rule is kept for Track B and for every other input (superseded for discharge in Track A by D8/A10)** (no interpolation) so the shadow forecasts stay comparable to M3. **Exception, Track A and B (same rule, the 3-day cap enforced in both):** the newest daily-past days that have no MeteoSwiss reanalysis yet (1 to 2 measured, never more than 3) come from the stitched ICON series and are flagged `icon_filled_days`; more than 3 is a `past_weather` failure. Rows with filled days are not strictly M3-comparable and are always reported split by that flag.
Each failure is stored as a failed attempt with a reason code (`past_discharge`, `past_weather`, `future_weather`,
`statics`, `late_icon_cycle`) and counted on the scoreboard (A8). A late or missing ICON cycle is a recorded
failure, not a silent skip (Plan 800 M5). `max_nan` is a SAP3 pre-predict gate only; shape/length shortfalls
are the model's responsibility.

**Amendment, owner decision 2026-12-16 (DRAFT until reviewed; see A10).** The first manual Track A run failed every gauge on `past_discharge`:
the stored live record has holes (our own ingest downtime plus single hours with 4 of 6 readings), and the hard rule above (any absent bucket fails the
gauge) turns each hole into a failure. The owner decided: (1) the model route must tolerate gaps in one discharge series, up to a bound measured in A10a, with
NaN passed to the model and no interpolation; (2) holes in the live record are filled from the BAFU open hourly files where those have the hour (real
measurements, not estimates); (3) a gauge with missing data fails alone, never the other members of its group (already how `run_group_forecast` works:
each gauge is recorded as unavailable and the loop continues; A10b pins it with a test); (4) Track A is the route to build, Track B stays the evaluation
source until the D7 switch-over. The ICON-day rule (at most 3 days, flagged `icon_filled_days`) is unchanged, and the M3 comparison rows are still reported
split by the new `discharge_missing` counts, because filled or NaN-bearing issues are not strictly M3-comparable.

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
ending 00:00 on the 1st of some months is missing; same rule M3 used) and nothing less. The 802 files cover complete months; the current month's open bulk file (published hourly values about 1.5 h behind now, measured 2026-12-12) is downloaded once a day by a small job on the mini into a separate folder `~/bafu_hourly_live/` and never over the 802 files; the runner reads the 802 files, then that live file, then the stored 10-minute readings (order of precedence), **with no gap filling at all (owner decision 2026-12-12: this is the model's weakness and is kept; Track B only, Track A is changed by D8/A10)**: a hole in the 56 three-hour bins or in the daily past is a `past_discharge` failure. A stale file shows the same way. Measured expectation with the live file and no fill: about 87 % of gauge-issues run. The DB session sets `SET TRANSACTION READ ONLY` (the repo has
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
maps. These pass **unchanged** unless named (two `test_register_deployments.py` tests are named in A5a): `tests/unit/adapters/test_forecast_interface_adapter*.py`,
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
  *Recommend: skip capture for this model by default* (a check of `config.shadow_model_ids` before the capture call at `run_group_forecast.py:1326`, stores
  `incomplete_evidence("shadow_model")`, about 5 lines); the inputs stay reproducible from the archives. If capture is
  ever enabled, `capture_group_evidence` (`forecast_evidence.py:429-462`) must record the daily branch first.
- **D3 checkpoint: DECIDED yes by the owner 2026-12-16 (recommendation accepted); was: before A1.** Copy once under the staged-incoming folder, record both SHA-256, original untouched;
  owner or modeller confirms it is the M3 file. *Recommend yes* (Track B already does it; reuse its hashes).
- **D2 history: DECIDED yes by the owner 2026-12-16 (recommendation accepted); was: before A6.** Load the Plan 802 hourly history into the observation store. *Recommend yes*, with the A6 gates.
- **D7 switch-over: DECIDED yes by the owner 2026-12-16 (recommendation accepted); was: before A9.** One source per (gauge, issue) on the scoreboard: Track B until the switch date, Track A after;
  the overlap window (7 days) is only an A-versus-B comparison, never counted twice. *Recommend yes.*
- **D8 gaps: DECIDED by the owner 2026-12-16 (after the first manual Track A run, see A10); DRAFT amendment until reviewed.** Track A is the route to build. The model route tolerates gaps in one discharge series up to a bound measured in A10a (NaN, no interpolation); holes in the live record are filled from BAFU's open hourly files where those have the hour; one gauge's missing data never fails the others of its group. Supersedes the 'never fills' sentence of the gap policy for discharge only; ICON-day rules are unchanged.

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
without an explicit `cycle_time` (the cron case) are covered by the A8a tests (`test_run_forecast_cycle_shadow.py:267, 294`); A5b adds only the NWP-staleness assertion if missing.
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
**A2c Member-column delivery (PR, review yes, ~90 lines + ~250 lines tests; found by the A3 implementer 2026-12-16, plan text reviewed 2026-12-16).** The adapter cannot deliver member-suffixed future columns to a GROUP model. The shim (A3, `_shim.py:723-808`) reads, per future series keyed by the canonical name, the columns `^name_(\d+)$` plus `datetime` and `available_at_us`; a series with no member columns is shared by all members; member sets must agree across variables and branches (`_station_members`, `:732-748`, refused by the shim, not the adapter). FI's validator accepts any number of numeric value columns (`forecast_interface/input/_validators.py`), so only the SAP3 adapter blocks it. **Sites** (`adapters/forecast_interface.py`): `_frame_with_column` (`:2404`, raises `ConfigurationError` at `:2415` for a missing bare column; that error is pinned for non-ENSEMBLE variables by `tests/unit/adapters/test_forecast_interface_adapter_nan_gate.py:958-975` and stays); `_future_known_inputs` (`:2298`, reaches the secondary branch through `_secondary_spatial_inputs`, `:2244`/`:2260`); the future NaN gate (`:1406`, `_variables_over_nan_tolerance`, `_missing_value_count` `:1450-1462`); `_missing_branch_columns` (`:1725-1741`, compares `branch.future_dynamic_features`, bare names, `types/model.py:474`, with the frame: with only `name_k` columns every gauge would get `INPUTS_UNAVAILABLE` at `:1693-1698`, so it must accept `name` or `name_k`); `_slice_to_future_steps` (`:2324-2360`); `_input_series_from_frame` (`:2384`); `evidence_inputs` (`:1527-1541`) must not raise. `:1377` and `:2371` are the past leg and stay untouched. **Rules.** Resolve by frame content (no plumbing of `ensemble_mode` into the gate): member columns present win; otherwise a bare column keeps today's behaviour (the member columns of the name resolved by reuse of `nwp_coverage.member_indices` / `col_matches_feature`, `services/nwp_coverage.py:74-130`, not a new regex). Members win over a bare column as in `ensemble_fanout._slice_member` (`:197-230`); a bare column is still accepted because station fan-out delivers bare columns after slicing (`nwp_coverage.assess_future_coverage` calls a bare-only ENSEMBLE feature inadequate; do not "fix" that contradiction here). `_input_series_from_frame` selects `[timestamp, *member_columns]`. `_slice_to_future_steps` drops a row only when ALL member columns are null (`pl.any_horizontal(...)`), a real NaN survives and is counted. The NaN gate counts the worst member: the max over member columns of (nulls + NaNs), not the sum, under the unchanged key `future_known.<name>` (A4b derives the `detail` category from those keys); this also catches a gauge whose member k is an all-null column in the stacked group frame. **Failure, not a raise:** a new pre-check in `_member_problem` (`:1643-1665`, before `_variables_over_nan_tolerance` at `:1647`) returns `INPUTS_UNAVAILABLE` for an ENSEMBLE variable with neither a bare nor a member column; the pre-check applies only to ENSEMBLE variables. The adapter cannot know "21": it delivers whatever members exist (a test documents that 3 of 21 are delivered unchanged; A4b enforces 21). **Gate:** a fake FI model that records the delivered columns; a real `InputSeries` built from a multi-column frame; both branches; bare column still accepted; precedence; worst-member NaN excludes the gauge; per-variable `future_steps` slicing; `evidence_inputs` does not raise; the adapter output fed through the real shim `_split_members` in the aquacast CI shard with a fake inner model; the daily path byte-identical. Record in the PR that the layout is a SAP3 convention pending FI issue #2. Must merge before A4b (A4b produces the `name_k` columns for both branches: M3 gave each member its own daily future). **FI issue draft #2 (owner files it; not blocking):** "FI does not define the data layout of an `ensemble_mode=ENSEMBLE` future-known `InputSeries` (`docs/input_requirement.md:110` says only that ensemble or single traces are needed). SAP3 uses `name_<k>` columns; please define it."
**A4a Pure helpers (PR 5, review yes, ~300 lines + goldens).** In `services/`. **Reuse first** (review round 5): the complete-bucket
grid and rules (`operational_inputs.py:759, 831-1000`), `_freshest_control_points` (`:709`), `fetch_lookback(member_ids=control)`
(`protocols/stores.py:565`; M3's past leg is also control-member only, `scripts/m3_extract_inputs.py:11`), and `TimeGrid(step, phase)` with
`lookback_bounds` (the CET day is a fixed UTC+1 day: `TimeGrid` phase 23 h, buckets start at 23:00 UTC; as merged in A4a, `CET_DAY_GRID`). New code only for: `complete_bucket_resample(frame, step, *, phase, rule)` (sum needs every
native slot; mean the stated minimum; else the bucket is absent; `resample_to_time_step` stays untouched), the end-stamp to start-stamp
conversion in one place, ICON hourly to 3 h bins, the stitched past leg (the 12 h lead cap and the lead-0 exclusion: `tp` is stored
de-accumulated and its first step has no interval, `operational_inputs.py:678-682`, as `stitch_past_hourly` does,
`scripts/m3_core.py:99-117`). **Copy, do not move**, the logic out of `scripts/m3_*.py` until switch-over: Track B's live runner imports those
files. The scripts are retired after the exit gate (a closing cleanup line, owner rule "no custom scripts kept"). **Goldens (changed 2026-12-16):** the mini holds only the B0 outputs, not the M3 input bundles, so the oracle is the scripts' own pure functions (`scripts/m3_core.py`) run on small synthetic hourly frames in the test, with the expected values committed; end-to-end equality with Track B/M3 is the A5c check. Gate: the helpers equal the script functions on the synthetic frames (values); a 3 h bin with one missing hour and a SUM partial day are absent.
**A4b Assembly and failure mapping (PR 6, review yes, ~600 lines + tests; after A3 and A4a).** A **separate function** for two-branch
models, dispatched at one call site in `assemble_group_operational_inputs_outcome` (def `run_group_forecast.py:513`, the `assemble_station_operational_inputs` call `:564`); the ~480-line daily
monolith `assemble_station_operational_inputs` (`operational_inputs.py:1192-1953`) is not branched inside. Gate: daily outputs
byte-identical. **Which source feeds which branch:** primary (3 h) past weather = the stitched ICON control leg of A4a, never reanalysis;
secondary (daily) past weather = stored daily reanalysis, its 1 to 3 day lag tail built from the ICON control member with A4a's
`complete_bucket_resample` on the CET day grid (phase 23 h = UTC+1) over `fetch_lookback(member_ids=control)` and `_freshest_control_points` (fixed-CET days, as
Track B's `bin_to_cet_days`, `scripts/m3_core.py:160-205`), never more than 3 days, beyond that a `past_weather` failure. The existing
`fill_past_forcing_tail` is NOT reused: it buckets on UTC days with no phase and has no cap (`operational_inputs.py:831-1000`,
`training_data.py:255-269`). **Where the filled-day count is stored:** in `OperationalInputMetadata`, then in the `SHADOW_ISSUE`
record's per-gauge detail (A5b), written for successful issues too; A9 reads it as `icon_filled_days` (the forecast row and, per D4, the
evidence have no such field). This is weather only; discharge is never filled. **Discharge:** hourly means first (5-of-6 ten-minute
readings; an A6-imported hourly row counts as one complete hour, end-stamped), 3 h bins need 3 of 3 hours, CET days 23 of 24. **Dense
frames:** both branches are emitted dense with NaN in every hole, because the adapter's `max_nan` check (`forecast_interface.py:1450`) counts
only NaN values in rows that are present, so an absent row would reach the model and fail the whole batch (A2b note b); today only
daily group models are densified (`operational_inputs.py:1307-1316`) and `_conform_past_frames` pads only wholly missing frames
(`run_group_forecast.py:284-344`). **A3 result (PR 817 review): the checkpoint declares `max_nan` for past discharge equal to its lookback (210 daily, 56 at 3 h), i.e. the adapter's NaN gate is effectively off for discharge** (precipitation and temperature declare 0, so their gate works). So A4b does NOT rely on the adapter for discharge: it fails a gauge with `past_discharge` when any required discharge bucket in either branch's lookback is absent (the Track B no-fill rule: 5-of-6 hourly, 3 of 3 for a 3 h bin, 23 of 24 for a CET day), and it enforces the expected 21 members per gauge in the weather columns (the shim accepts a single member as a valid ensemble). **Failure mapping.** Today the group assembler maps an assembler `None` to `CADENCE_MISMATCH` (`run_group_forecast.py:602`) and a
discharge hole surfaces later as `NAN_TOLERANCE_EXCEEDED`; `MISSING_REQUIRED_TARGET` fires only for an empty frame (`:610`). The new function returns a
small frozen result type (inputs or a `(reason, detail)` failure), mapped where `:564` and `:602` map today, and `GroupMemberInputIssue` (`types/group_input.py:24-27`) gets one optional field `detail: str | None =
None` carrying the category the scoreboard needs (`past_discharge`, `past_weather`, `future_weather`, `statics`, `late_icon_cycle`); the
counts already exist in `_InputProblem.counts` (`forecast_interface.py:1658-1662`, keys such as `past_known.discharge`); the NaN-gate issues are
built inside the adapter (`assess_group_inputs`, `:1638-1640`), so A4b edits that site to set `detail` from those keys. The field is shared with the
Nepal path: a test shows it stays `None` for the daily path. A6's hourly-row convention is a test fixture dependency, not a code dependency. Reasons: weather `INPUTS_UNAVAILABLE` /
`INSUFFICIENT_FUTURE`, statics `MISSING_DECLARED_STATIC`, a resolved weather cycle that is not the issue `WEATHER_EXPIRED` (**owned here**,
A4b compares `cycle_time` with `issue_time`; A5 only maps the cycle source). Gate: each rule gives its reason and category; leakage test
(data stamped after the issue changes nothing); daily tests unchanged.
**A5a Registration (PR 7, review yes, ~200 lines + tests).** A second deployment in `cli/register_deployments.py` on the **default pool**
(the ML stack is in the forecast-cycle worker image only, `docker-compose.yml:90`; no new pool or worker service), concurrency 1, cron from
a new env var that **defaults to empty, and an empty value becomes `cron=None`** (the `DeploymentSpec.cron` default), so a deployment with no
cron is inert. The Nepal skip (`docker-compose.nepal-cloud.yml:51`) is belt and braces, tested by a test that reads the compose file:
`register_all` registers every spec on every host, and a scheduled Nepal registration would fail four times a day with an unknown-model
`ConfigurationError` (`_select_cycle_models`). `DeploymentSpec.parameters` is `tuple[tuple[str,str]]` (`:79`) but `model_ids` must be a
list (`_parse_model_selection`, list check at `run_forecast_cycle.py:2600`), and the name-keyed special cases (`:356`, `:396`) need the new
name or its parameters and overlay are dropped on re-register. `tests/unit/cli/test_register_deployments.py:141` (`len(specs) == 15`) and
`:473-476` (pool set) are **named exceptions** to "tests pass unchanged". The offset test reads the daily cron string and the measured
maximum duration, never assumes 00/06/12/18 (the READY schedule plan `2026-12-12-forecast-cycle-schedule.md` may move the daily cron to
03:30/09:30/15:30/21:30). The scratch sweep (`meteoswiss_nwp.py:740-754`) deletes other child directories, so the offset must exceed the daily
run's maximum duration (**value, measured 2026-12-16 by the A5a implementer from the mini's Prefect DB: the longest scheduled daily run since 2026-11-24 ended 85 min 08 s after its scheduled start, 99th percentile 82 min, longest since 2026-11-30 44 min; runs before 11-24 took up to 2 h 37 min**). PR 820 chose the activation cron `30 1,7,13,19 * * *` (a placeholder in tests and docs, 90 min after the current daily `0 */6 * * *`, a thin 5 min margin); A5c re-measures with a real shadow run and settles the value from the 12-28 ICON probe analysis. The reverse overlap is also checked in A5c: the shadow run must end before the next daily run starts (under the schedule plan's `30 3,9,15,21` the 01:30 shadow run has 2 h before the 03:30 daily run, which resolves a different ICON cycle, and the daily scratch sweep would delete the shadow run's directory while it is still running; the default-pool worker has no `--limit`, so runs can overlap). Window: no earlier than the ICON cycle's delivery plus the daily run's maximum duration (the issue is selected by the A5b floor trick, so the next cycle publishing does not change which cycle is resolved; a late run only costs a longer queue); the shadow run re-fetches the same ICON cycle (double download, safe: `on_conflict_do_nothing`,
`weather_forecast_store.py:46`). Gate: both cron strings, offset test, Nepal skip test, the cron default is empty.
**A5b Stamp, source mapping, failure record, evidence skip (PR 8, review yes, ~350 lines + tests).** **Two times, separated:** the
stored `issued_at` is the nominal issue `floor(scheduled_start_time, 6 h) - 6 h` (run-name source `:2561-2575`; a retry keeps it; with an explicit `cycle_time`, a manual run in A5c, `issued_at` is that value); the NWP "now" given to the fetch is
`issue + 6 h`, derived from the issue itself for every all-shadow run (equal to `floor(scheduled_start_time, 6 h)` for a cron run, and defined for a manual run with an explicit `cycle_time`, A5c); an explicit `cycle_time` with a slot that is no longer published makes the walk-back resolve a different cycle, which A4b then refuses (`WEATHER_EXPIRED`). Whether the fetch short-circuits for a cycle already stored is unverified (the insert is `on_conflict_do_nothing`, so a redundant fetch is safe). For a cron run: `floor(scheduled_start_time, 6 h)` (07:30 gives 06:00; a cycle slot has age 0, under any positive `nwp_cycle_min_age_minutes`, so the
06Z slot is skipped and the walk-back lands on the 00Z cycle = the issue; the guard is config-dependent, code default 105, `config.toml:33`
has 210; handing the fetch the nominal time itself would make 00Z "too_recent" and fall back to 18Z, `meteoswiss_nwp.py:635, 657`). The
derivation is needed because without an explicit `cycle_time` `resolved_cycle_time = clock()` (`run_forecast_cycle.py:1117-1123, 3741-3745`).
The scheduled start time (`prefect_runtime.flow_run.scheduled_start_time`, not the injected `clock`) is read once at flow entry and passed as a parameter, so a fake-clock test of four issues a day is possible. An explicit `cycle_time` must lie on a 6 h boundary, else issue and resolved cycle differ and A4b gives `WEATHER_EXPIRED`. Only the fetch's `cycle_time` (`:4310-4322`) takes the second value, in all-shadow runs, and the nominal issue becomes the flow's own
`cycle_time`. The heartbeat needs no carve-out text: A8a already sets `daily_heartbeat_store=None` for any shadow run
(`run_forecast_cycle.py:3402-3403`, tests `test_run_forecast_cycle_shadow.py:267, 294`); A5b keeps only a test that an all-shadow cron run
without `cycle_time` writes no `NWP_DELIVERY` staleness record if A8a does not already cover it. The walk-back sets `fallback_used = (step > 0)`
(`meteoswiss_nwp.py:657`), true on every shadow run, so in an all-shadow run "resolved cycle == issue" maps to `NwpCycleSource.PRIMARY`
(`run_forecast_cycle.py:4437-4443`), with a test; the equality itself is checked in A4b. **Failure record:** one `pipeline_health` record per run, new
`PipelineCheckType.SHADOW_ISSUE` (`types/enums.py:222`, text column; `status` limited to ok/warning/critical, `db/metadata.py:2647-2653`; its
`cycle_time` is the nominal issue), status OK or WARNING, detail = reasons and `detail` categories by gauge, and `icon_filled_days` per gauge, for successful issues too. It is written through `pipeline_health_store`, NOT `daily_heartbeat_store` (A8a sets the latter to `None` for every shadow run, `run_forecast_cycle.py:3403`, so reusing the heartbeat writer would silently write nothing); `pipeline_health.subject` is NOT NULL (`db/metadata.py:2650`): the subject is the model id; the detail is keyed by station code (as the scoreboard does) so A9 can join. The record is defined as **the expected members minus the members with a stored forecast**, with the reason taken from `unavailable_members`/`detail` where present, otherwise `model_failure`, `model_dropped` or `qc_rejected`. It must cover **every path** where a member can end up without a stored forecast: assembly exception (`run_forecast_cycle.py:5258-5266`), `group_assembly.inputs is None` (`:5277-5285`), `run_group_forecast` returning `results={}` after a `ModelPredictionFailure` or exception (`run_group_forecast.py:1395-1430`), a partial batch where stations are dropped with only a log line (`:1451-1473`, adapter `forecast_interface.py:1808-1815`), QC-rejected payloads (`:5348`) and `_admitted_group_results`, besides `unavailable_members` (`:5331`). The NWP-abort path (`ForecastCycleAbortedError`, `:4396-4410`) raises before the group loop: for a shadow run the record is written (status WARNING, reason `late_icon_cycle`, or `nwp_fetch_failed` for a hard fetch failure) before the raise. Docs to update: `docs/conventions.md:541` and `docs/spec/types-and-protocols.md:331` (enum tables). A missed run is caught by the A9 dead-man. **Valid-time convention:** A5b states in the PR whether a stored 3 h forecast's valid time is start- or end-stamped; the shadow scoreboard asserts END (`extract.py:204-211`); A5c checks it on the first manual issue. **Evidence skip (D4 decided
yes):** `if assignment.model_id in config.shadow_model_ids: evidence = incomplete_evidence("shadow_model")` before the
`capture_group_evidence` call (`run_group_forecast.py:1326-1337`; ~5 lines; no model attribute, because the adapter forwards none and it
would need two copies in `model_registry.py:162, 196`); the store accepts it (`forecast_store.py:287-312`). A5b's gate checks that the evidence
backup and publication-proof code (`ops/evidence_backup_*.py`) treat the INCOMPLETE row as normal. A rerun of an issue hour is resolved by `_resolve_retry` (`forecast_store.py:891-960`, `services/forecast_retry.py:35-40`): an identical rerun returns the stored id; a rerun with different values or artifact (`VALUES_DIFFER`, `ARTIFACT_DIFFERS`) supersedes the stored row with a replacement; other rows raise `ForecastRetryConflictError`. Scoreboard reads return only current rows (`forecast_store.py:752-758`). Gate (fake-model unit tests only, CI has no checkpoint): fake
clock, four issues a day; a rerun does not duplicate; daily deployment not blocked; the failure record on every path listed above; the stamp and PRIMARY
mapping; the evidence backup and publication-proof code treat the INCOMPLETE row as normal. The A5c equivalence run is **not** a PR gate: see A5c.
**A1 Roster (ops, after A3 deployed and A8a).** Not blocked by A5. Order, because the daily cycle would otherwise load the model: (1) the image
with A3 is deployed to the mini by the orchestrator; (2) record whether the mini uses the legacy or the deployment-owned discovery route (private
config, unverified so far); (3) `shadow_model_ids` is set in the mini's private config and the worker restarted; (4) only then import and assign.
Tools: `flows/import_model_artifact.py`; `scripts/create_station_group.py` (needs `--tenant` and `--network`) for the 35-gauge group;
`python -m sapphire_flow.cli.assign_group_model --tenant T --group-name G --model M --time-step-hours 3 --priority N --apply`. The assignment is
always created ACTIVE (`model_onboarding.py:1118-1124`; an existing INACTIVE one is refused, `group_model_assignment.py:108`), which is safe
because A8a only loads a shadow model for an explicit `model_ids` selection. Pick `--priority` numerically larger than every daily model's (lower number is higher priority, ascending sort), so the model is never
`is_primary` in Forecast Lab (`forecast_lab/snapshot.py:330-350`; the group-versus-station priority interplay is unverified: check in the first
manual run). Never assign on a host whose config lacks the `shadow_model_ids` entry. Record both checkpoint SHA-256 (D3): `best.pt` 46519609d0c0223ab38669fe997984235e92b2167fb31f575a73ea7649ad376d (Track B manifest) and `config.yaml` 1c5a5ff27670d7262669719e2cd1674c8ce408164866fb006bf679ead324dc25 (packaged byte for byte in A3, PR 817).
**A6 Discharge history (ops, after D2).** No CLI turns the 802 parquet into the per-station CSV the loader reads (`cli/load_station_observations.py`:
`--csv --time-column --value-column --apply`, m3/s, source MEASURED, QC afterward). One-time conversion by an AGENTS-style heredoc, shown in the
PR and not kept as a script; output hashes recorded. **Side effect to settle first (new in round 5):** loading hourly history before each
gauge's first live row extends the record every consumer sees at those gauges: the Swiss daily models (daily means over hourly rows, not 144
ten-minute rows), training and hindcast, QC baselines, thresholds, skill. Before loading, list the consumers that read rows before 2026-08-29 and
state the effect; the orchestrator acknowledges it (a short-record daily model may start running or retraining). Gates: dry run per gauge; loaded
values equal the files in m3/s; stamps line up with the first live day (end-of-interval); load only before each gauge's first live row (unique
key `db/metadata.py:690-697`, with a conflict test); rows flagged `QC_SUSPECT`/`QC_FAILED` are excluded from model input
(`MODEL_INPUT_QC_STATUSES = QC_PASSED, QC_UNCHECKED`, `input_quality.py:46`; hourly cadence may trip rate-of-change rules built for 10-minute data), so a
flagged flood peak becomes a `past_discharge` failure: count them per gauge and stop for the owner if more than 0.5 % of rows are flagged;
2251, 2252, 2206, 2414 excluded.
**A5c Pre-cron equivalence (ops, after A1, A6, A10 and A5a/A5b deployed; first manual run 2026-12-16 19:05 UTC failed every gauge, see A10).** Not a PR gate. Through the SAP3 path with manual `model_ids` runs (cron
still off), forecasts for the B0 issues at gauges 2009 and 2056 equal the Track B/M3 output within the B0 bounds. Inputs differ **by design** at
the ten gauges where stored 10-minute readings and the hourly bulk differ by 2 to 20 % (plan line 141): Track B reads 802 files, then the live
hourly bulk, then stored readings, Track A reads 802 hours only before each gauge's first live row and, after A10, in the live holes (an imported hour replaces that hour's live mean, as A10b (2) builds it; A10c writes only hours with fewer than 5 live readings, so in practice live wins whenever it has at least 5 of 6 readings, where Track B lets the file win) and the raw readings otherwise. So equivalence is
asserted only at gauges outside that list, and the 7-day live overlap A versus B at switch-over is the real comparison. Pre-checks: the ICON weather rows for the B0 issues (2026-11-13 12Z, the month-seam issue, the gauge-2056 issue) are still in the mini DB (retention not verified) and the A6 history covers 210 days before each issue; the fetch behaviour is A5b's. Then one manual issue:
inspect the row, the failure record, the valid-time convention, Forecast Lab (not `is_primary`). **Readers are tested before the cron is enabled**, not after switch-over:
the API list (no model filter), Forecast Lab, the network overview (`api/network_overview.py:775-790`, every model of the last 168 h), and
`extract sap3`. Only then is the cron env var set (this is the activation).
**A10 Gap tolerance and hourly gap fill (`status: READY` for A10a, A10b, A10c, A10d and A5d, set by the orchestrator 2026-12-16 after two independent review rounds of the exact text (final diff re-read at commit cead02830 plus two verbatim wording fixes); A10e stays `status: DRAFT` (conditional); added 2026-12-16 after the first manual run; owner decision D8).**
Evidence (first manual run, 2026-12-16 19:05 UTC, flow run ddd23ca5, 36 s, 0 forecasts): all gauges failed `past_discharge`. Reproduced read-only with the
A4b code at gauges 2009, 2056, 2210: 37, 10 and 10 CET days of the 210 had fewer than 23 usable hours (live ingest outages), and one 3 h bin failed at
all three because one hour (2026-12-16 08:00) had 4 of 6 readings (`MIN_READINGS_PER_HOUR` 5, `_DISCHARGE_3H` min_slots 3, `_DISCHARGE_DAY` min_slots 23).
Track B passes because it reads the 802 hourly files first; A4b only treats on-the-hour rows *before the gauge's first live row* as imported hourly means
(`_hourly_discharge`), and A6 loaded only before it.
Order (smallest first, owner rule "side line"): A10a and A10b (parallel), A5d, A10c as a one-shot fill with A10d, one shadow run; the **recurring** fill deployment of A10c is
decided after that run from the residual failure rate.
- **A10a Sensitivity (ops, no PR, after A3).** Blank parts of the past discharge in the B0/M3 replay inputs and measure what the checkpoint does. Units: a blank *hour*
  NaNs its 3 h bin (rule 3 of 3) and two blank hours NaN a CET day (rule 23 of 24), so state the bound in bins and days, not hours. Scenarios: (i) scattered single hours (1, 2, 5, 10 % of the 210 days),
  (ii) one whole missing day, (iii) a 3-day block, (iv) the newest 3 h and 6 h bins missing. The checkpoint was trained with whole-channel and element masking on discharge (vendored yaml, p_channel 0.3, p_random 0.2)
  and no contiguous-block or newest-bin masking, so (iii) and (iv) are the real risk. First prove, for every scenario, that the pinned aquacast and the A3 shim **return forecasts or a `ModelFailure` and never raise**
  (a raise inside `predict` fails the whole group, `run_group_forecast.py` group path returns no results with the exception, so D8 point 3 holds only for anticipated input failures; a raise is an A3 fix). Assert the declared discharge
  `max_nan` equals the lookback on both branches (the yaml sets no `min_past_discharge_fraction`) and that `available_at_us:discharge` stays set on NaN rows (its absence blanks all discharge, the M3 failure).
  Report per scenario the median per-gauge MAE ratio against the unblanked run and the Plan 800 grade. Output: a tolerance proposal (missing days, missing bins, longest run, whether the newest bins must be present) for the owner
  to accept; proposed acceptance bar: median ratio rises by at most 0.02 and the grade stays A. Reuse `scripts/m3_*.py`; no new kept script. Sub-daily outputs carry no data-availability flag
  (the aquacast branch for it is unmerged), so the counts in A10b are the only marker.
- **A10b Tolerant assembly and counts (PR, review yes, ~500 lines + tests; after A4b and A5b, the bound is a parameter and the constant is set after A10a).** In `services/subdaily_operational_inputs.py`:
  (1) replace "any absent discharge bucket fails the gauge" by the A10a bound; absent buckets stay NaN (no interpolation) and keep `available_at_us:discharge`; beyond the bound the gauge fails with `past_discharge` and a message that names the counts.
  (2) **Imported hours must beat live rows at the same stamp.** `fetch_observations` orders by (timestamp, source) and `_hourly_discharge` de-duplicates by timestamp with `keep="last"`, so a live `measured` reading at HH:00 would
  silently drop an imported `manual_import` row at HH:00 (found in review). Split imported rows (on the hour, source `MANUAL_IMPORT`) from live rows **before** any de-duplication, de-duplicate per (timestamp, source), let an imported hour
  replace the live-derived mean for that hour and drop that hour's live readings from the 5-of-6 count. The existing rule for on-the-hour rows before the first live row stays (the 147,527 A6 rows need no relabelling).
  (3) Carry `discharge_missing_days`, `discharge_missing_bins` and `discharge_imported_hours` through `OperationalInputMetadata`, `ShadowGaugeOutcome`, `group_member_outcomes`, `shadow_issue_detail` and `run_forecast_cycle`
  (today only `icon_filled_days` travels), document them in the `SHADOW_ISSUE` detail, and make `extract sap3` (`services/scoreboard/sap3_shadow.py`, which already joins `icon_filled_days` from SHADOW_ISSUE) report issues with and without discharge gaps as separate rows (A9 follow-up inside this PR; A9 is merged, so A10b builds on it).
  Tests: a gap hour with live readings at HH:10..HH:40 and at HH:00 plus an imported HH:00 row yields the imported value; one gauge beyond the bound fails while two others in the same group forecast and the flow completes;
  scattered gaps within the bound reach the model as NaN, not as values, and NaN rows keep `available_at_us:discharge`; a gap beyond it fails with the right reason; the leakage test and the 12 h cutoff are unchanged; the failure label order stays as in A4b.
- **A10c Hourly gap fill (PR, review yes, ~350 lines + tests; after A10a and A1; registered as an unscheduled deployment so it can be run once on the mini; the deployment reads an optional cron env var, unset means unscheduled, the recurring schedule is A10e).** One new flow `fill-bafu-hourly-gaps`, **reusing** the Plan 802 / B1
  download, checksum and parse code in `services/bafu_hourly.py` (no new script; the existing load CLI cannot be used, it is `MEASURED`-only with no `--source` and a `MEASURED` hourly row would collide with live rows on the unique key).
  For each gauge of the shadow group (member list from the group, not hard-coded; excluded gauges read from `config/bafu_units.py`, a test shows the flow refuses 2251, 2252, 2206, 2414) and each hour **from the gauge's first live row** to now:
  an hour counts as present if at least 5 live readings exist or a `MANUAL_IMPORT` row exists on it (the window starts at the gauge's first live row, so the A6 hours are never touched); otherwise write one END-stamped hourly row from the file (m3/s), source `MANUAL_IMPORT`.
  Month seam: START-stamped files put the hour ending 00:00 on the 1st into the previous month's file; the fill reads both months and a test covers it. **QC:** the new rows go through the same stage-1 QC as `cli/load_station_observations.py`
  (`run_stage1_qc` with the 2 h context); the dry run reports how many filled hours QC would flag; gate as in A6: stop for the owner if more than 0.5 % of filled rows are flagged (flagged rows leave the hole open, `input_quality.py:46`).
  Idempotent through the unique key; dry run by default; a summary per gauge (hours filled, hours still missing) in the pipeline health record. Recurring (A10e): cron 15 min before each shadow start, last 3 days only (the BAFU file is about 1.5 h behind, measured 2026-12-12, so the issue + 7 h run is covered); the full window is the A10d backfill.
  Tests: stamp convention (the file hour ending at h equals the mean of the readings in (h-1 h, h]) on a fixture; no overwrite of any live row; a rerun writes nothing; a file that fails its checksum writes nothing.
  Side effects to list in the PR: daily models and the network overview read all sources, so filled hours enter daily means with slightly different weighting (one row in a day of six-per-hour rows, `resample_to_time_step` weights rows equally); Forecast Lab, the scoreboard and the Swiss overview ignore `MANUAL_IMPORT` rows by their own filters;
  the unit write guard covers only `measured`, so the excluded-gauge test above is the only protection.
- **A10d Backfill and re-run (ops, after A10b, A10c and A5d).** Run the flow once from each gauge's first live row (dry run first, counts per gauge and QC flags, orchestrator checks them against the A10a bound), then repeat the manual shadow run (A5c).
- **A10f Two-tier gap bound (owner decision 2026-12-17, `status: READY` for the PR; measured in A10a).** A10a result: a missing NEWEST 3 h bin costs about +13 % MAE, a missing newest CET day about +12 %, older gaps are harmless up to about 10 % of days (21 of 210) and 7 of 56 bins; the model never refuses on NaN. Rule (replaces the 0/0 placeholders of A10b): (1) older days: at most 10 of 210 CET days missing, in runs of at most 3 days; older 3 h bins: at most 7 of 56 missing; beyond either bound the gauge fails alone with MISSING_REQUIRED_TARGET / past_discharge and the counts. (2) Newest bin or newest day missing does NOT fail the gauge: it forecasts and is labelled `degraded_input` (new SHADOW_ISSUE detail key per gauge, true when the newest 3 h bin or the newest CET day is absent), and degraded issues are excluded from the Track A vs Track B comparison and from the scoreboard headline (reported as a separate row, like issues with imported hours). Shadow only: when this model leaves shadow use, tier (2) becomes a hard refusal (record in the switch-over task). Constants named and documented; tests for each tier, the labelling, and the scoreboard separation; independent review of the PR.
- **Update 2026-12-19 (A10f merged #849, deployed; Plan 809 faster extraction merged #850/#852, deployed; measured on the mini).** (1) Spec nit from the A10f review: the "runs of at most 3 days" bound counts OLDER days only; the newest day or bin is tier 2 and is not part of any run, so "run of 3" is not an absolute cap on consecutive missing days. Tier 2 (`degraded_input`) must become a hard refusal when the model leaves shadow use (switch-over task A7). (2) Shadow rerun 2026-12-17: 38 of 40 gauges forecast, 0 degraded; 2034 fails past_discharge (BAFU's own file has the 8-17 Aug 2026 hole, ages out of the 210-day window about 2027-03-15), 2024 fails past_weather (invalid basin outline, Plan 517). (3) **Daily cycle timing after Plan 809** (scheduled runs, durations from `forecast_cycle.complete`): 2026-12-18 18Z 799 s, 12-19 00Z 910 s, 12-19 06Z 712 s (was 2245 s on 12-18 06Z; the 85 min maximum cited for the shadow offset came from the slow-extraction era). STAC listing plus download is now the largest phase, 313-398 s (it ran up to about 18 min in a manual run on 12-17), then the DB insert (about 205 s). Recommendation: keep the reviewed activation value `30 1,7,13,19 * * *` (margin now about 75 min over a 15 min run); do not shorten it before the 12-28 ICON probe analysis and about ten days of scheduled run times; update the orchestration standard's 85 min figure in the PR that enables the cron. (4) The log line `nwp.cycle_too_recent age_minutes=0.0` is by design for scheduled cycles: the candidate for the run's own slot (e.g. 18:00) is not yet published, so the daily run uses the cycle one slot earlier (12Z at 18:00). It is not a wall-clock bug. (5) Four stations fail every daily cycle (2116 Koblenz, 2392 Rheinau, 2615 Basel-Klingenthalfaehre, 2623 Oberwald): `operational` with parameter discharge, but the database holds no discharge observations for them at all, only water level (2116, 2615) or water temperature (2392, 2623); all daily models fail with no observations. This is the onboarding-without-substance defect, not a Plan 809 effect (unchanged 178 of 183 since 12-18 18Z). Needs an owner decision: demote to non-operational for discharge, or deliver discharge.
- **A5e Shadow-model reader hardening (owner decision 2026-12-19, `status: READY` for the PR after the A5c reader checks).** Findings of the read-only reader check on the 12-17 shadow forecasts: the network overview (`api/network_overview.py:573-592`, `:775-790`) lists the shadow model as an ordinary extra model at all 38 gauges with no marker; `extract sap3` without `--model-id` (`cli/scoreboard.py:174-185`) includes shadow rows with unshifted start-stamped times; the alert path (`run_forecast_cycle.py:5630-5634`) has no shadow guard (off today only because `enable_forecast_alerts=false` and the model declares NO_EVENT_INFORMATION). Do: (1) hide models in `config.shadow_model_ids` in the network overview (assignment list and forecast query; the API forecast list and Forecast Lab keep showing them, per D5); (2) `extract sap3` excludes shadow models unless `--model-id` names one; (3) shadow ensembles never reach the alert step: built as a per-model filter before the alert partition (`_without_shadow_models`), not a run-level `not shadow_run` check, because the run flag is true only when EVERY selected model is shadow and would miss a mixed run. **Merged as #854 (2026-12-19, independent review READY-WORTHY).** Known follow-up (minor): `extract sap3` calls `load_config()` even when `--model-id` is given, so it needs `SAPPHIRE_CONFIG` outside the compose containers (fail-closed); call it only when no `--model-id` is passed, with a clear error. Tests per item with a mutation each (drop the filter -> test red); docs (touchpoint maps); one PR, independent review; no behaviour change for non-shadow models. Gate: the overview of a gauge with a shadow forecast lists only its daily models; the unfiltered scoreboard extract has no shadow rows; a shadow run never reaches alert creation.
- **A10e Recurring fill (conditional, ops + one registration line).** Only if the residual failure rate after the first shadow run needs it: give the A10c deployment a cron 15 min before each shadow start and set it in the host environment like `SCHEDULE_FORECAST_CYCLE_SHADOW`. The 7-day exit run uses the recurring fill if A10e was triggered.
- **A5d Weather scratch space (ops, before A5c; may become a small PR).** The first manual run could not fetch the ICON cycle: the daily run leaves 2.7 GB in the 4 GiB scratch tmpfs, free space 1.3 GB is below
  `disk_guard_scratch_soft_gb` 1.5 and the fetch is skipped (`nwp_unavailable_runoff_only`), even though the resolved cycle (12Z) is already in the scratch. A scheduled shadow run right after a daily run would hit the same.
  First measure whether the fetch reuses an existing cycle directory; if the guard (`_check_disk_space`, `adapters/meteoswiss_nwp.py`) fires before the reuse check, fix it there (small PR, review yes); otherwise lower the soft limit in the host overlay (hard limit 0.5 stays) and record the value.
**A9 Scoreboard and dead-man (PR 9, review yes, ~350 lines + tests).** `extract sap3` already reads stored forecasts
(`cli/scoreboard.py:149-163`, `services/scoreboard/extract.py:154-181`; q25/q50/q75 are among the seven levels), so new here: a reader of the
`SHADOW_ISSUE` failures, the D7 merge rule (one source per gauge and issue), and `icon_filled_days` for SAP3 rows (read from the `SHADOW_ISSUE` per-gauge detail,
A5b; the shadow view requires the column, `extract.py:184-199`). A watchdog check for the age of the newest `SHADOW_ISSUE` record, reusing
the freshness probe with a new URL and the existing alert-once policy (a thinner version than the full `probe_forecast_freshness` stack:
`ops/watchdog.py:306-340, 431-520, 873-950, 1374, 1708-1751, 2362-2390`); it reads `/health/detail?check_type=...` with a larger limit and takes the max `cycle_time` (the store orders by `checked_at DESC`, `store/pipeline_health_store.py:33-35`, so `limit=1` would let a manual rerun of an old issue turn the check red), ages by `cycle_time`, and alerts when the age exceeds 14 h plus grace (the record is written about 7.5 to 8 h after the nominal issue and the cadence is 6 h). It is **off by default** (URL or env unset, like the A5a cron): the probe treats `no_records` as stale and A5c runs before the cron is enabled. The failure reader fetches a large limit (no time-window argument exists) and filters on `cycle_time`; a rerun can leave two records per issue, so it takes the latest per `cycle_time`; failures by gauge use the A5b definition (expected minus stored). Gate: no gauge-issue counted twice; stopped schedule shows red.
**Switch-over.** After A5c and 7 days of both tracks issuing, A-versus-B comparison on identical issues; then switch the scoreboard source
(D7), stop Track B and its dead-man the same day; then retire `scripts/m3_*.py` and `scripts/subdaily_shadow_*.py`.
**A7 Measure (after switch-over starts).** (Added with A10: compare Track A with Track B only on issues with zero missing and zero imported discharge hours, on the intersection, because Track B fails where Track A now succeeds; the by-design input difference is Track B: file wins in overlaps, Track A: live wins with at least 5 of 6 readings because A10c never writes such hours.) One day of rows (35 x 4 x 24 x 7 = 23,520 quantile rows; member rows would be 70,560, 99 dense
levels about 332,000) and the growth per year written here; check `extract sap3` returns issue, valid time, quantiles, `model_artifact_id`;
**A5b review finding (2026-12-16, expected, to be confirmed in A5c):** SAP3 stores the model's output time unchanged; aquacast converts END to START only when the FI it runs against has no `PeriodLabel`; SAP3 pins FI c1faa2e (0.2.10), which has it, so the stored label follows the checkpoint's `model.time_convention.hourly`; the vendored yaml has none, default `start`. So SAP3 rows are expected START-stamped (first `valid_time` == `issued_at`), Track B adds +3 h in `m3_core.long_rows`, and `sap3_forecasts_to_long` passes `valid_time` through unchanged: **A9/D7 must shift SAP3 3 h rows by +3 h before the merge**, and A5c checks on the first manual issue (a) first stored `valid_time` equals `issued_at`, (b) the stored `period_definition` label, (c) the checkpoint's pickled `time_convention` has no `hourly: end`. (The main checkout's `.venv` is stale, FI 0.1.20: do not check there.) A manual A5c run must also wait at least 3.5 h after the ICON cycle, because the fetch time issue + 6 h bypasses the 210-minute minimum-age guard for an explicit `cycle_time`. the stored valid-time convention was stated by A5b and checked in A5c (`shadow_forecasts_to_long` requires the END stamp, `extract.py:204-211`); A7 re-confirms it on the day of rows. `compute_skills` is hindcast-driven per `model_id`
(`flows/compute_skills.py:109-167, 381`): low risk, not a blocker; the pooled combination is covered by A8a's test
(`test_run_forecast_cycle_shadow.py:242-265`).

#### Implementation order and gates
A2a, A2b and A8a are merged. 1. A3 (both discovery modes), A2c, then A4a, A4b (needs A3: the checkpoint's `max_nan`, lookbacks, units). 2. A5a, A5b.
3. A1 as soon as A3 is deployed (not blocked by A5); D3, D4 decided. 4. D2 decided, then A6. 5. A5c, then activation (cron on). 6. A9 +
switch-over; A7; then the exit gate below. 7. No PR merges with a daily-path test edited, except the Plan-156 tests and the two
`test_register_deployments.py` tests named in A5a; full suite after the last PR.

```json
{
  "B": {"B0": [], "B1": ["B0"], "B2": ["B1"], "B3": ["B1", "B2"], "B4": ["B3"]},
  "A": {"A2a": [], "A2b": ["A2a"], "A8a": [], "A3": ["A2b"], "A1": ["A3", "A8a"], "A6": [],
        "A2c": ["A3"], "A4a": [], "A4b": ["A2b", "A2c", "A3", "A4a"], "A5a": ["A3", "A8a"], "A5b": ["A3", "A4b", "A8a"],
        "A10a": ["A3"], "A10b": ["A4b", "A5b", "A9"], "A10c": ["A10a", "A1"], "A10d": ["A10a", "A10b", "A10c", "A5d"], "A10e": ["A10d"], "A10f": ["A10b"], "A5e": [], "A5d": [],
        "A5c": ["A1", "A6", "A10d", "A5a", "A5b", "A5d"], "A9": ["A5b"], "A7": ["A9", "A5c"]},
  "after": {"exit": ["A7"], "806": ["exit"]}
}
```

Exit gate (A): below. Exit gate (B): see the end of this section.

## Exit gate (Track A)

On the mini, with the model issuing live: at least one stored forecast per issue hour (00/06/12/18Z) for every
gauge that has complete inputs (discharge gaps within the A10a bound count as complete), for 7 consecutive days, **a forecast row, not a green cycle**; the Plan 804
scoreboard prints one row for the model against BAFU and persistence on those issues, with sample sizes; the
failure path is exercised by a real or injected gap (a discharge gap beyond the A10a bound and a withheld ICON cycle),
showing a failure with its reason and category (the stored `SHADOW_ISSUE` record) and no forecast, never an exception; the A5c reader tests passed before the cron was enabled; the shadow-only tests (A8) pass in CI; a gauge whose gaps exceed the A10a bound fails alone with `past_discharge` while the other gauges of the group forecast in the same run.

## Risks and open decisions (plain language, with recommendation)

- **D1 (decided 2026-12-12): Route B now**, Route A later as the general sub-daily onboarding.
- **D2 The 210-day daily window cannot be filled from the live record until about March 2027.** **Track B: resolved**, the runner reads the Plan 802 files and the stored 10-minute readings, no import. **Track A (decided yes 2026-12-16):** we can load the open BAFU hourly history into the observation store for the 35 gauges, a one-time import of historical measured values, or wait. *Recommend: load it, labelled as imported history, with the unit and stamp convention checked at the first gauge (end-of-interval, m3/s).*
- **D3 Where the checkpoint lives (Track A: decided yes 2026-12-16, recommendation below accepted).** M3 used a Dropbox copy. **Track B: resolved**, copy once to a fixed folder on the mini (B0). *Track A recommend: copy once onto the mini under the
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

### Result of the Track B exit gate (read 2026-12-20, 08:00 UTC; recorded by the orchestrator)

**Not met.** 29 issues exist (2026-12-13 00Z to 2026-12-20 00Z). Forecast rows exist for 529 gauge-issues, about 54 % of the 980 (35 gauges x 28 issues) the gate needs, against the 80 % required. Two things drove it: (1) about 17 gauges never forecast in the normal issues because the past weather lacks reanalysis for the newest days ("210 newest days lack reanalysis", cap 3), plus single incomplete 3-hour bins at others; (2) since the 2026-12-17 18Z issue all 40 gauges fail every issue ("k of 56 three-hour bins incomplete"), caused by the hole in the BAFU hourly files on 2026-12-17 (not recoverable, see the outage note in the shadow runbook); 12 consecutive issues with 0 forecasts so far. Every failed issue has its failure row with the reason, so the failure path itself works (injected-gap evidence still counts). The heartbeat stays `ok` for runs with 0 forecast gauges; the separate dead-man job correctly reports FAIL on that condition every hour. The failures leave the 7-day look-back window about 2026-12-24, after which Track B can resume forecasting. Track B's role from here is a cross-check for the SAP3 route (the SAP3 forecast for 2026-12-17 06Z matched Track B's for the same issue, median difference 0.3 % of the median); it will not be used as the exit evidence for the evaluation. The independent hand recomputation (B4) is deferred until a week of Track B forecasts exists after the failures clear, or is done on the SAP3 route's first week instead, whichever the owner prefers. No number from this section is a model result.

## Delivery [A+B]

One PR per code task (A2a through A5b are the high-risk ones; A1, A5c and A6 are ops steps with no PR), patch version bump with each code commit as AGENTS.md requires (script-only PRs too; tags come from main automatically, never by hand or on a branch), one independent review per the list
above, full test suite after the last code change. Docs updated with each (`docs/touchpoint-maps.md`, the
model interface note, `docs/standards/orchestration.md` for the new deployment). No deployment to a
production environment exists; staging (the mini) deployment is by the orchestrator.
