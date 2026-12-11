---
status: DRAFT
created: 2026-12-11
plan: 804
title: Scoreboard that scores BAFU, our live models and offline model runs on the same gauges and hours
scope: One repeatable operator tool that reads measured discharge, the BAFU forecast archive, SAP3's stored forecasts and offline model outputs, aligns them on issue time and lead hour, and writes one table of flood-event and error scores. Sub-daily from the start. Not the model runs (M3), not Google (no overlap with BAFU, see Plan 800 M0), not a Prefect flow, not a dashboard page, not ensemble scores.
depends_on: []   # T1–T5 need nothing; T6 needs the Plan 802 hourly history for event levels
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

**Comparison grids.** (a) The 3-hourly UTC grid of the sub-daily model. (b) The daily UTC grid, so daily
models take part. Truth is averaged to the grid step. Quantiles are never averaged: BAFU's p25/p50/p75 are
taken as published at the valid times that fall on the grid (averaging quantiles does not give the quantile
of the mean); any grid coarser than a source's own step is a labelled approximation. No source is scored
on a grid finer than its own.

**Same-sample rule.** Every comparison is computed on the intersection of gauge × issue time × valid time
that all compared sources have. The number of dropped rows per source is printed.

**Pairing across sources.** Each model issue time is paired with the newest BAFU run issued at or before
it, and the age difference is stored in the table, never hidden. Leads are always counted from the
forecast's own issue time. Daily models are paired per issue day. The median age difference per source is
printed. Persistence is computed by the scoreboard: last measured hourly mean at the
issue time, held flat.

**Metrics**
- **Event level:** the gauge's 95th percentile of the hourly (or 3-hourly, or daily, per grid) measured
  discharge, computed from the record strictly **before** the evaluation window (Plan 802 hourly history).
  A gauge with less than 5 years of pre-window record is left out of event scores and listed.
- **Event:** a run of consecutive grid steps of truth above the level; runs separated by less than 24 h
  are merged. Per gauge and issue time: observed = any exceedance of truth inside the forecast horizon;
  alarm = forecast exceeds the level at any valid time in the horizon. Hit = both, miss = observed only,
  false alarm = alarm only. POD, FAR, CSI are computed from these counts. For each hit, peak timing error
  (hours) and peak size error (percent) compare the forecast's highest value in the horizon with the
  observed event peak inside it. Detection is reported twice: with q50 and with q75, never one alone.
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

T1 Measure what the data really are (no code merged). On the mini, read-only: the BAFU run step and what
its timestamps mean (interval start, interval end or instant), by comparing against measured discharge on a
quiet day at three gauges; how many runs per gauge per day exist and whether runs are ever missing; the
length of the 10-minute record per gauge. Record answers in this plan. **Gate:** the alignment rules above
are confirmed or corrected from the numbers.

T2 Extractors. One command per source writing the long table to parquet: BAFU archive, SAP3 stored
forecasts, observations, thresholds. Runs on the mini (inside the existing container or a host script, as
the data sit there) or on exported files. **Gate:** row counts per source printed and match the source
counts within 1% on a hand-checked gauge.

T3 Alignment and persistence: pure functions with tests on small synthetic frames (missing hours, runs
that start mid-day, a source with a different step, daylight-saving switch days on the local-day variant).

T4 Metrics and events: pure functions with tests on synthetic series where the answer is known by hand
(one perfect forecast, one late by 3 hours, one that misses, one false alarm, all-zero series, a gauge with
too few events).

T5 CLI that runs extract, align and score, and writes `scores.parquet` plus a short markdown table.

T6 Exit run: BAFU vs persistence vs `cmal_small` on the overlap window since 2026-07-10 for the shared
gauges, with sample sizes. **Gate:** one independent reader re-computes two gauges by hand from the raw
files and agrees to the printed numbers; one of them has a known missing BAFU run.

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
