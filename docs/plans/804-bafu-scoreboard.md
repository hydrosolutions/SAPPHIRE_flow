---
status: READY   # set by the orchestrator 2026-12-11 after three independent reviews of the final text
implementation: T2-T5 implemented 2026-12-11 on branch feat/804-scoreboard (code in services/scoreboard/, CLI `python -m sapphire_flow.cli.scoreboard {extract bafu|sap3|observations|levels, score, report}`); T6 exit run and T2 row-count gate need the mini and are not run
created: 2026-12-11
plan: 804
title: Scoreboard that scores BAFU, our live models and offline model runs on the same gauges and hours
scope: One repeatable operator tool that reads measured discharge, the BAFU forecast archive, SAP3's stored forecasts and offline model outputs, aligns them on issue time and lead hour, and writes one table of flood-event and error scores. Sub-daily from the start. Not the model runs (M3), not Google (no overlap with BAFU, see Plan 800 M0), not a Prefect flow, not a dashboard page, not ensemble scores.
depends_on: [802]   # only the small per-gauge event-level table from the Plan 802 history (or the 10-minute record if T1 shows it long enough); T1–T5 can start now
blocks: [800 M3]
related: [800, 111, 198]
open_decisions: []   # decided 2026-12-11 by the orchestrator under the owner's D2r: event level from the pre-window record; both q50 and q75 detection reported
source: Plan 800 M1. The owner asked (2026-12-11) to run M3 first; M3 needs this scoreboard.
---

# Scoreboard (Plan 800 M1)

## Why

Plan 800 asks one question: is a sub-daily model as good as, or better than, the BAFU forecast? Nothing
today answers it. The existing live skill numbers are hindcasts on reanalysis and cannot be compared with
BAFU (Plan 800 M0 item 6). Forecast Lab compares BAFU and SAP3 only as the newest run, per day. We need
one place where every source is scored the same way, on the same observations, at hourly resolution.

## Decisions already taken (do not reopen)

- Flood detection decides (Plan 800 D2). Rivers only (D3). Results may leave the team (D4).
- Event definition (D2r, owner 2026-12-11): per-gauge **high-flow events**, discharge above the gauge's own
  95th percentile; official BAFU danger-level scores are added when such events occur.
- Open data only. No Google in this plan: the Google reforecast ends 2025-12-31 and the BAFU archive starts
  2026-07-10, so they never overlap.
- Operator tool, not a flow. Results are files plus a printed table. The dashboard stays as it is.

## What we reuse (checked in the code on 2026-12-11)

| Need | Existing code | How |
|---|---|---|
| Read one BAFU run (p25, median, p75, min, max, quality flags) | `services/forecast_lab/bafu_archive.py`: `read_bafu_run` takes any `issued_at` | Call it for every archived run. The run listing helper is private; T2 makes it public (one-line change) or lists the files itself. The native step comes from the separate step helper. |
| Station list, thresholds, observations | `services/forecast_lab/db_sources.py`, `adapters/bafu_thresholds.py` | Read-only. `fetch_observation_window` returns only QC-passed measured readings: see Truth below. |
| SAP3 stored forecasts by issue time | none: the existing queries return the latest or one cycle only | New read-only store query (T2). |
| Peak and danger-level logic | `services/forecast_peaks.py`, `services/skill/service.py` | Read for definitions only (`PeakQuantile` already names q50/q75). They are daily and probability based, so the hourly scoring is new code that follows the same definitions. |

New code (small, pure functions on polars frames): alignment, metrics, events.

## Design

**One long table per source** (the only contract between extract and score):
columns `source, model, station_code, issue_time_utc, valid_time_utc, lead_hours, q25, q50, q75`
(BAFU publishes only these three) plus optional `q_min, q_max`, all in m³/s. A model that
delivers an ensemble or more quantiles is reduced to the same three columns by empirical quantiles of
the members (ensemble) or by picking the nearest published quantile levels. Offline model outputs (M3) are
written by the M3 runner in this same table; each model's issue-time convention (for example a daily
model's issue hour) is stated in the model's row of the small config file.

**Truth:** hourly mean discharge per station from the stored 10-minute measured readings (the same series
for every source). Hours with fewer than 5 of 6 readings are missing and skipped, never filled. QC: readings
flagged as erroneous are dropped, but T1 counts how many readings above the gauge's P95 the QC removes;
if it removes flood peaks the rule is changed before any score is computed.

**Time convention.** T1 decides whether BAFU forecast values are instants or interval means and whether
timestamps mark interval start or end. The same convention is then applied to truth and to every
forecast; no source is shifted by hand.

**Comparison grids.** (a) The 3-hourly UTC grid of the sub-daily model. (b) A daily grid for daily models,
using each daily model's own day convention (stated in the config file; local day where the modeller
trained on local days), with truth and BAFU averaged over that same day. Truth and BAFU are both averaged
to the grid step: BAFU's hourly median and quartiles are averaged over the step. This is a labelled
approximation (the mean of medians is not the median of the mean); T1 checks its size by scoring BAFU
alone on the hourly and on the 3-hourly grid. No source is scored on a grid finer than its own step.
Event levels and results belong to one grid and are never compared across grids.

**Common horizon and same-sample rule.** A comparison uses the shortest horizon among the compared sources
(72 h when the sub-daily model is in it). Every comparison is computed on the intersection of gauge ×
*model* issue time × valid time inside that horizon that all compared sources have. The number of dropped
rows per source is printed.

**Pairing.** Each model issue time is paired with the newest BAFU run issued at or before it, at most 6 h
older (otherwise that issue time is dropped from the comparison); the age is stored and its median per
source printed. Leads are counted from the model's issue time for both; BAFU's own lead is therefore longer
by its age, which is stated next to the table. A sensitivity run keeps only pairs closer than 3 h. Daily
models are paired per issue day. **Persistence:** the last complete hourly truth value that ended at least
2 hours before the issue time (observations lag 1–2 h), held flat.

**Metrics**
- **Event level:** the gauge's 95th percentile of measured discharge on the comparison grid, computed from
  the record strictly **before** the evaluation window. The record comes from the Plan 802 hourly history
  (only a small per-gauge table of levels is needed from it, not the full backfill); if T1 shows the stored
  10-minute record is already at least 5 years, that may be used instead. A gauge with less than 5 years of
  pre-window record is left out of event scores and listed.
- **Event:** a run of consecutive grid steps of truth above the level; runs separated by less than 24 h are
  merged. **Ongoing events are excluded:** an issue time is dropped from event scoring when the last
  available truth at the issue time is already above the level. For the remaining issue times, per gauge:
  observed = truth exceeds the level at any valid time in the common horizon; alarm = the forecast exceeds
  the level at any valid time in the common horizon. Hit = both, miss = observed only, false alarm = alarm
  only. POD, FAR, CSI come from these counts. For each hit, peak timing error (hours) and peak size error
  (percent) compare the forecast's highest value in the horizon with the observed peak in it. Detection is
  reported twice, with q50 and with q75, never one alone. Neighbouring issue times see the same flood, so
  counts are autocorrelated: tables show the number of independent events and no significance claim is
  made from issue-time counts.
- Official BAFU danger-level scores use the same code and are printed only where events occurred (optional,
  only if cheap).
- Reported alongside: pinball loss at q25/q50/q75, mean absolute error, NSE, skill against persistence,
  by lead bucket (0–6 h, 6–24 h, 1–3 d, beyond; buckets with fewer than 30 pairs are not shown).
- Every number carries its sample size. **Minimum event count:** fewer than 10 independent events (distinct
  days across all compared gauges, so one flood seen at several gauges counts once) means the table is
  labelled descriptive and no ranking is printed.
- Scores from forecasts issued before a model's training end date are marked `contaminated` and excluded
  from rankings (training end dates from Plan 800 M0 item 10 live in one small config file).

## Tasks

T1 Measure what the data really are (no code merged). On the mini, read-only, answers recorded here:
(a) the BAFU run step and what its timestamps mean (interval start, interval end or instant), found by
comparing against measured discharge on a quiet day at three gauges, pass = one convention fits all three
within one step; (b) runs per gauge per day and any missing runs; (c) the length of the stored 10-minute
record per gauge (decides the event-level source); (d) how many readings above the gauge's P95 the QC
removes, pass = under 1%, otherwise the QC rule is changed; (e) the size of the averaging approximation
(BAFU alone scored on the hourly and the 3-hourly grid). **Gate:** each pass criterion met or the rule
above is changed in this plan before T2.

T2 Extractors. One command per source writing the long table to parquet: BAFU archive, SAP3 stored
forecasts, observations, thresholds. Runs on the mini (inside the existing container or a host script, as
the data sit there) or on exported files. **Gate:** row counts per source printed and match the source
counts within 1% on a hand-checked gauge.

T3 Alignment and persistence: pure functions with tests on small synthetic frames (missing hours, runs
that start mid-day, a source with a different step).

T4 Metrics and events: pure functions with tests on synthetic series where the answer is known by hand
(one perfect forecast, one late by 3 hours, one that misses, one false alarm, all-zero series, a gauge with
too few events, an ongoing event at issue time, two sources with different horizons, one flood seen from
several issue times).

T5 CLI that runs extract, align and score, and writes `scores.parquet` plus a short markdown table.

T6 Exit run: BAFU vs persistence vs `cmal_small` on the overlap window since 2026-07-10 for the shared
gauges, with sample sizes. **Gate:** one independent reader re-computes two gauges by hand from the raw
files and agrees to the printed numbers; if no real BAFU run is missing at either gauge, a deleted run in a
copy of the data stands in.

## T1 results (2026-12-11, measured on the mini, read-only)

- **(a) pass.** A BAFU forecast hourly value at time t equals the mean of our 10-minute readings over
  (t−1 h, t]: the timestamp is the **interval end**. Mean absolute error against that mean is 0.05–0.5
  m³/s at four gauges, against 0.4–5.4 for the instant at t and 0.7–9.9 for the mean over [t, t+1 h).
  The lead-0 median equals BAFU's own last measured point in 100% of runs, and the first median stamp equals
  the issue time. Truth is therefore built as the mean over (t−1 h, t] and stamped t. (One gauge, 2029, is
  hydropeaking and cannot tell conventions apart.) **Conflict to resolve in Plan 802 T1:** Plan 800 M0 item 3
  says the bulk-file timestamps are interval start; the bulk and forecast conventions must be compared
  against the observation store before the bulk history is used as truth.
- **(b)** Horizon 117 h (hourly, 118 points). About 7 runs a day at UTC 03, 05/06, 09, 13, 15, 17, 21;
  964–969 runs per gauge since 2026-07-10. Gaps, identical at all 40 gauges (collector, not gauges):
  2026-07-30 to 2026-08-11 (13 days), 2026-08-12 13:00 to 08-13 09:00, 2026-11-18 09:00 to 11-19 ~06:00.
  Those periods drop out of every comparison. Each file also carries BAFU's own "Measured" trace.
- **(c)** The stored 10-minute record is short: most gauges start 2026-08-29 (~103 days), two on 2026-07-03,
  three on 2026-11-17, one ends 2026-10-22; before that only daily manual-import values. **Event levels
  cannot come from the stored record: Plan 802 is required.**
- **(d) pass.** Of 26,980 readings above each gauge's own P95, 21 (0.08%) are suspect and none failed QC;
  265 (1.0%) were still unchecked (newest readings). The suspect flags come from the rate-of-change rule
  (max 50). Caveat: the P95 here came from an autumn record, not a flood regime, so a real flood may trip the
  rule more. Truth keeps suspect readings and drops failed ones; counts are printed.
- **(e)** Scoring BAFU alone on the 3-hourly instead of the hourly grid changes MAE by about 2% and NSE by
  ≤ 0.005 at two gauges, but flatters the score by 9% MAE and 0.05 NSE at a third (2085). The 3-hourly
  averaging is therefore not negligible. Rule added: BAFU is also scored on its native hourly grid in every
  table, and the two are shown side by side.
- Gauge codes (40): 2009 2011 2016 2018 2020 2024 2029 2030 2034 2044 2056 2063 2085 2091 2099 2104 2106
  2135 2143 2152 2155 2167 2170 2174 2176 2181 2205 2210 2215 2243 2265 2288 2289 2346 2368 2457 2473 2494
  2602 2634.
- Not measured: averaging the 10-minute readings straight into 3-hourly blocks; scores by lead.

## Out of scope

Running any model (Plan 800 M3), Google, lake levels, ensemble CRPS, a Prefect flow or dashboard page for
the scores, anything that writes to the stores.

## Risks

- BAFU's published band is p25–p75 only, so BAFU cannot be scored like an ensemble. Mitigation: the three
  quantile columns above.
- Dry window: few events. Mitigation: the minimum-event rule and the 95th-percentile event definition.
- Kept out as optional extras unless cheap: Wilson intervals, KGE, local-day variant, danger-level rerun.
- Persistence and BAFU may be on a different hourly convention from measured data. T1 settles it before any
  score is computed.
- Pairing BAFU runs and model issue times can favour one side if ages differ. The age difference is a table
  column and a sensitivity run uses only pairs closer than 3 hours.

## Delivery

One PR (code, tests, docs), patch version bump, one independent review of the diff. No deployment needed:
the tool is run by hand.

## T6 findings (2026-12-11, first run on the mini)

- **Bug found and fixed (branch `fix/804-daily-native-grid`):** a model whose own step equals the grid step
  (daily model on the daily grid, 3-hourly model on the 3-hourly grid) lost every row, because the grid step
  assumed hourly input. Such tables are now used as they are (`align.place_on_grid`), after an optional
  per-model `stamp_shift_hours`; a table off the grid is refused with an error naming that setting. A block
  that starts before the issue time is dropped, as for averaged hourly tables, so a CET-day daily model loses
  its first value (the block that began one hour before issue). Hourly tables on the hourly grid are left as
  they are. Tables with any other step below the grid step (for example 2 h on a daily grid) are skipped with
  a log line only; they do not appear in the dropped-row counts.
- **Day convention is configuration, not inference.** `score --grid-origin-hours -1` (24 h grid only; the CLI
  refuses it with other grids) makes blocks end at 23:00 UTC, the fixed-CET day the modeller trains on
  (recorded in the project notes on the modeller's conventions; not re-checked here). A daily model that stamps
  CET day D as `D 00:00 UTC` needs `stamp_shift_hours = 23` in `[models.<name>]`; `-1` reads the same stamp as
  CET day D-1. The origin is stored in the scores table (`grid_origin_hours`) and shown in the report heading.
- **What the data say about the stamp:** an ad hoc check on the mini (not a committed test) compared lead-0
  values of `cmal_small` with measured daily means for four candidate days; all gave a 13–14% median error, so
  the data do not decide. The comparison with BAFU and persistence was therefore run under both readings
  (shift 23 and shift -1) and is reported as a sensitivity, not as one result.
- **Limit:** event levels from Plan 802 are quantiles on UTC-day blocks; on the CET-day grid they are an
  approximation (quantiles of differently cut block means). The score step logs a warning when the origin is not
  0; the levels file carries no origin, so a mismatch cannot be detected from the files.
- **Event merging on a 24 h grid:** consecutive grid steps above the level are now one event (before, adjacent
  days differed by exactly 24 h and were counted as separate events, which inflated the independent-event count).

## T6 exit gate (2026-12-11)

Passed. An independent reader, working from the raw hourly files and this plan without reading the code, re-computed
two gauges (2016, 2018) on the 24 h CET-day grid and matched the tool's n and MAE for BAFU, cmal_small and
persistence (174 rows each; MAE 20.191, 32.552, 36.604). Deployed to the mini as `dev-57af6ce4`.
