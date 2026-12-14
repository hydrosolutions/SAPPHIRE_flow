---
status: READY   # set by the orchestrator 2026-12-12 after three independent reviews of the final text; READY covers Track B (B0-B4) only; Track A needs its own go and a re-review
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
| 3 | `adapters/forecast_interface.py:1026` (`_input_grid`), `types/model.py:227`, `services/hindcast.py:505`, `services/run_group_forecast.py:196` | Inputs carry one `time_step` and one time grid per model call. | A2 |
| 4 | `models/aquacast/_shim.py:157, 354` | Precipitation unit translation refuses any non-daily step ("mm/day over a non-daily step", Plan 181). The checkpoint's precipitation and target are per 3-hour step. | A3 |
| 5 | `models/aquacast/_shim.py:945-990` + `configs/*.yaml` | A model is a shim subclass plus a packaged yaml whose SHA-256 must match the artifact manifest. No sub-daily class or yaml exists. | A3 |
| 6 | `services/operational_inputs.py:204, 481, 498, 906` (and `:408`, `:807-819`) | NWP-to-model aggregation, past-gap fill and the 'complete bucket' check accept `time_step == 1 day` only, on UTC-midnight buckets; the 3-hourly native-step logic exists only for IFS-to-daily. | A4 |
| 7 | `services/training_data.py` (`aligned_lookback_bounds`, `resample_to_time_step`, `floor_to_time_step`) | Generic in `time_step`, so the 10-minute store can be binned to 3 h and to days; verify with tests, no change expected. | A4 test |
| 8 | `flows/run_forecast_cycle.py:1117-1124, 2567-2575`, `_fetch_nwp_task` (`:1596`) | The cycle takes one `cycle_time` and is cron-scheduled once a day; the run name is hourly (`forecast-%H`), so four runs per day are nameable. The NWP fetch and grid-staleness checks key on the cycle, not on the day. Whether the daily cycle can be run with a model filter four times a day without double-writing needs T-A5. | A5 |
| 9 | `flows/operational_weather_prepare.py:167, 196`, `flows/operational_weather_horizon.py:169`, `types/operational_weather*.py` (`require_midnight`), `adapters/recap_operational.py:313` | The Plan 261 selected-weather machinery (Nepal/gateway route) is daily and midnight-only. **Not used for this model**; Swiss ICON runs through the older `_fetch_nwp_task` path. Do not extend it. | none |
| 10 | `types/daily_output.py:54`, `types/daily_evaluation.py:40`, `services/daily_forecast_*`, `services/evaluation_forecasts.py`, `config/evaluation_forecasts.py` | The daily-evaluation/one-shot stack hard-codes daily and the literal `cmal_small`. **Out of scope**; the sub-daily model must not enter it. | none |
| 11 | `config/deployment.py:171-182` (`phase if time_step == 1 day else 0`) | Time-grid phase for non-daily steps is already zero: no change. | none |
| 12 | Observation store | The live record is 10-minute; most Swiss gauges start 2026-08-29 (Plan 804 T1c), about 103 days, **shorter than the 210-day daily lookback**. Plan 802 history exists only as parquet files on the mini. | A6 |
| 13 | `forecasts` / `forecast_values` (`db/metadata.py:1238, 1393`) | `time_step_seconds` is stored per forecast; the natural key includes `issued_at`, so four issues a day do not collide. One row per member per valid time; evidence blobs are the large cost (mini: 142 GB, excluded from dumps). | A7 |
| 14 | Alerts and API | `AlertEligibility.NO_EVENT_INFORMATION` already suppresses alerting for a model (`flows/run_forecast_cycle.py:1274-1325`, `types/ids.py:64`; the `cmal_small`/`cmal_pool_pt` precedent at `_shim.py:957`). A new forecast is `RAW`; `GET /api/v1/forecasts` has no status filter, so RAW rows may be served. | A8 |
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

A1 Artifact and roster. Decide where the checkpoint lives (see D3), record `checkpoints/best.pt` SHA-256 and
`config.yaml` SHA-256, list the 35+5 gauges. **Gate:** hashes recorded in this plan; the artifact imports to a
test database through `import_model_artifact_flow` (`_read_staged_artifact`: staged under the read-only incoming
root, SHA-256 checked) without `train`. If the file is larger than the flow's limit, say so and change the limit
here, not in the flow.
A2 Multi-resolution delivery in the FI adapter (audit 1-3). Replace the two fail-loud guards by delivery of every
declared branch: `dynamic` carries one entry per time step, each with its own grid, lookback and future leg;
past-only branches keep working. Single-branch models must be byte-identical in behaviour. **Gate:** tests
first: a two-branch fake model receives both branches complete; a branch with a missing step returns
`ModelFailure`, not an exception; every existing single-branch adapter test passes unchanged; the Plan 156
guard tests are rewritten to assert delivery. Review: **yes**, high-risk (shared boundary, FI conformance
check against `interface/protocol.py`, `input/requirement.py`, `interface/result.py`; a real FI gap gets a
drafted FI issue, not a workaround).
A3 Shim: sub-daily class and yaml (audit 4-5). Unit translation per 3-hour step for precipitation and target
(mm/step <-> m3/s via area / 10.8), the daily branch keeps mm/day. **Gate:** unit round-trip tests at 3 h and
24 h; the old daily refusal still fires for a model that is daily-only and mislabeled; the yaml hash matches the
imported manifest. Review: yes (units are the usual silent error).
A4 Input assembly for a multi-branch model (audit 6, 7, 15). Move the pure parts of `m3_core.py` /
`m3_extract_inputs.py` into `services/` with tests: ICON hourly to 3-hourly bins, past leg from earlier cycles,
CET-day daily bins, complete-bucket checks at 3 h. Build both branches' past and future for one assignment.
**Gate:** the A4 output equals the M3 bundle for 3 issues at 2 gauges (golden files, values not text); the gap
rules above produce failure reasons; the existing daily path tests pass unchanged. Review: yes.
A5 Sub-daily cycle (audit 8). A separate deployment of the forecast cycle, scoped by model id to this model and
by cycle hour (00/06/12/18Z), pool and concurrency limit separate from the daily cycle's (limit 1 per
deployment; the daily cycle is not delayed). Wait/skip rule for a late ICON cycle: retry for up to N minutes,
then record a failure. **Gate:** with a fake clock, four runs a day produce four issues; a daily cycle running
concurrently is not blocked; a rerun of the same hour does not duplicate (natural key). Review: yes (central
flow). Touchpoint map for the forecast cycle must be read first (`docs/touchpoint-maps.md`).
A6 Discharge lookback (audit 12). Past discharge comes from the stored 10-minute observations binned to 3 h and
to CET days (mean, complete-bin rule); the first 210-day window is missing in the store, so the Plan 802 hourly
history is loaded for the 35 gauges (D2) before the first issue. **Gate:** a gauge with 210 days of input yields
no failure; a gauge with one missing day fails with `past_discharge`; the loaded history equals the Plan 802
parquet to the last digit, in m3/s (LINDAS litres-per-second stations are not in the roster).
A7 Storage and the 804 read path (audit 13). Forecasts go to `forecasts` / `forecast_values` as today (no new
table), `time_step_seconds=10800`. Quantity: 35 gauges x 4 issues x 24 steps x 21 members = 70,560 value rows a
day, about 26 million a year, a few GB with indexes; the forecast evidence blobs are the big cost on the mini
(DB 336 GB, two tables excluded from dumps): D4. **Gate:** one day of production size is measured on the mini
and the growth per year written here; Plan 804 `extract sap3` returns the long table (issue time, valid time,
quantiles) for the model without change, or the change is a one-line filter.
A8 Shadow-only guarantees and monitoring. Model declares `AlertEligibility.NO_EVENT_INFORMATION`; its forecasts
are excluded from alert checking, review, publication selection, the Forecast Lab and `GET /api/v1/forecasts`
unless a request names the model explicitly (default: hidden). **Gate (tests):** a forecast above a threshold
creates no alert; the model never appears in the default API listing, the review queue or the dashboard; the
publication gate rejects it; a failure is visible in pipeline health with its reason code. Review: yes.

Exit gate (A): below. Exit gate (B): see the end of this section.

```json
{
  "B": {"B0": [], "B1": ["B0"], "B2": ["B1"], "B3": ["B1", "B2"], "B4": ["B3"]},
  "A": {"A1": [], "A2": [], "A3": ["A1"], "A4": ["A2", "A3"], "A5": ["A4"],
        "A6": ["A1"], "A7": ["A5"], "A8": ["A5", "A7"]},
  "after": {"exit": ["A8", "A6"], "806": ["exit"]}
}
```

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
- **D4 How much evidence to store.** Full evidence per forecast is heavy. *Recommend: store forecasts and
  failure reasons only (enough for scoring) and no per-forecast evidence blobs for this shadow model, unless
  Plan 807 provides a cheaper evidence store; check 807 before A7.*
- **D5 Scope drift.** This model must stay out of the daily-evaluation stack and the alert path. *Recommend:
  A8's tests are blocking and run in CI.*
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
