---
status: DRAFT
created: 2026-12-11
plan: 804
title: Scoreboard that scores BAFU, our live models and offline model runs on the same gauges and hours
scope: One repeatable operator tool that reads measured discharge, the BAFU forecast archive, SAP3's stored forecasts and offline model outputs, aligns them on issue time and lead hour, and writes one table of flood-event and error scores. Sub-daily from the start. Not the model runs (M3), not Google (no overlap with BAFU, see Plan 800 M0), not a Prefect flow, not a dashboard page, not ensemble scores.
depends_on: []
blocks: [800 M3]
related: [800, 111, 198]
open_decisions: []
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
| Read one BAFU run (p25, median, p75, min, max, native step, quality flags) | `services/forecast_lab/bafu_archive.py`: `read_bafu_run`, run listing by issue time | Call it for every archived run, not only the newest. |
| Station list, thresholds, observations, stored SAP3 forecasts | `services/forecast_lab/db_sources.py`, `adapters/bafu_thresholds.py` | Read-only queries. |
| Peak and danger-level logic | `services/forecast_peaks.py`, `services/skill/service.py` | Read for definitions only. They are daily and probability based, so the hourly scoring is new code that follows the same definitions. |

New code (small, pure functions on polars frames): alignment, metrics, events.

## Design

**One long table per source** (the only contract between extract and score):
columns `source, model, station_code, issue_time_utc, valid_time_utc, lead_hours, q25, q50, q75`
(BAFU publishes only these three) plus optional `q_min, q_max`, all in m³/s. A model that
delivers an ensemble or more quantiles is reduced to the same three columns by the extractor.

**Truth:** hourly mean discharge per station from the stored 10-minute measurements (the same series for
every source). Hours with fewer than 5 of 6 readings are missing and are skipped, never filled.

**Comparison grids.** (a) The 3-hourly grid of the sub-daily model (UTC): forecasts that are hourly are
averaged to the 3-hour step, truth likewise. (b) The daily grid, so daily models take part: every source is
averaged to the model's own daily convention, with the UTC day as the default and the local-day variant
run as a labelled sensitivity. No source is scored on a grid finer than its own.

**Pairing across sources.** Each model issue time is paired with the newest BAFU run issued at or before
it, and the age difference is stored in the table, never hidden. Leads are always counted from the
forecast's own issue time. Persistence is computed by the scoreboard: last measured hourly mean at the
issue time, held flat.

**Metrics**
- Decisive: per gauge, events above the gauge's 95th-percentile discharge: hit rate (POD), false-alarm
  ratio (FAR), critical success index (CSI), peak timing error in hours, peak size error in percent.
  A forecast "detects" an event when its q50 exceeds the level inside the lead window. A second row uses
  q75, because BAFU's published band is wide and fair treatment of both is required. Official danger
  levels run through the same code, reported only where events occurred.
- Reported alongside: pinball loss at q25/q50/q75, mean absolute error, NSE, KGE, skill against
  persistence, by lead bucket.
- Every number carries its sample size. Rates carry a Wilson interval. **Minimum event count:** fewer than 10
  events across the compared gauges means the table is labelled descriptive and no ranking is printed.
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
files and agrees to the printed numbers.

## Out of scope

Running any model (Plan 800 M3), Google, lake levels, ensemble CRPS, a Prefect flow or dashboard page for
the scores, anything that writes to the stores.

## Risks

- BAFU's published band is p25–p75 only, so BAFU cannot be scored like an ensemble. Mitigation: the three
  quantile columns above.
- Dry window: few events. Mitigation: the minimum-event rule and the 95th-percentile event definition.
- Persistence and BAFU may be on a different hourly convention from measured data. T1 settles it before any
  score is computed.
- Pairing BAFU runs and model issue times can favour one side if ages differ. The age difference is a table
  column and a sensitivity run uses only pairs closer than 3 hours.

## Delivery

One PR (code, tests, docs), patch version bump, one independent review of the diff. No deployment needed:
the tool is run by hand.
