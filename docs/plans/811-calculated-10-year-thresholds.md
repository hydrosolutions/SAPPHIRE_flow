---
status: DRAFT   # the orchestrator sets READY after one independent review; the planning agent never does
created: 2026-12-19
plan: 811
title: Calculated 10-year discharge threshold for BAFU stations without official danger levels
scope: One-off command that computes a single, clearly labelled daily-mean 10-year discharge level (bootstrap of annual maxima) for the BAFU stations that publish no discharge danger levels, stores it with a new source value `calculated`, and shows it as "calculated, not official". Does NOT touch the 165 authority stations, does NOT change QC rules, does NOT trigger alerts.
depends_on: []
blocks: []
related: [210, 215]
open_decisions: [acceptance ratio 0.6, day-coverage 90 %, 2079/2282/2283 data check]
risk: low   # one migration (check constraint + nullable columns) and one operator command
source: Owner 2026-12-19, after the public Swiss dashboard asked for thresholds on all stations; MVP demo, no production deployment, pragmatic and minimal.
---

# Calculated 10-year thresholds (DRAFT, not for implementation)

## Why
BAFU publishes no discharge danger levels for 22 of our 187 BAFU stations (checked 2026-12-19 on the public
station pages; 20 have no danger section, 2446 and 2447 have lake-level bands only). Those stations show no
threshold and no event scores. A single, clearly labelled "10-year" level lets the public dashboard and the
review pages evaluate them, without pretending it is an official level.

## Decisions already taken (owner, 2026-12-19)
- New threshold source `calculated`, separate from `authority` and `inferred`.
- Method: stochastic resampling of the station's own record. If that proves too complex, the station gets
  no threshold.
- Data: use all stored discharge, including unchecked (raw) and suspect values, because the Swiss example
  data are high quality and a flood peak must not be dropped. QC can be hardened later.
- Public site: calculated levels may be shown if marked "calculated, not an official BAFU level".
- Run as a one-off command (like the BAFU import), not a scheduled job.

## Scope
Discharge only. One level per station (not four). The 22 stations only; stations with official levels are
never touched. Nothing is written to the 165 `authority` rows.

## Method (proposed)
1. Take the stored discharge record. Use daily mean values, so the level is a **daily-mean** 10-year level.
   It matches how forecasts are compared; it is lower than an instantaneous HQ10 and must be labelled so.
2. Build annual maxima per calendar year; keep years with at least 90 % of days present and QC not failed.
3. Require at least 20 usable years. Otherwise: no threshold.
4. Bootstrap: resample the annual maxima with replacement (e.g. 5000 times); in each sample take the
   empirical 90 % quantile (a 10-year return level). Report the median as the threshold and the 5 to 95 %
   range as uncertainty.
5. Acceptance rule: ratio = (95 % bound - 5 % bound) / median. If the ratio is above 0.6, store nothing.
   0.6 is proposed from the trial below; the hydrologist confirms it.
6. Fixed random seed, so a rerun gives the same value.

Out of scope for now: fitted extreme-value curves, return periods above 10 years, instantaneous peaks.

## Stations (from stored discharge, 2026-12-19)
- Likely to qualify (20 or more years): 2078, 2185, 2352, 2403, 2446, 2447, 2462, 2488, 2491, 2068, 2613.
- Pending a data check, then qualify if sound: 2079, 2282, 2283 (see 'Data to check').
- No threshold: 2130 (5 years, 1981–1985), 2041 (under 1 year), and 2113, 2116, 2392, 2467, 2615, 2623
  (no discharge stored). Revisit when records grow.
- Stations 2068, 2613, 2462 and 2446/2447 have records ending in 2020; check whether newer data exist
  before computing.

## Storage and labelling (minimal)
- Add `CALCULATED = "calculated"` to `ThresholdSource` (`types/enums.py`). Required: the store builds the enum from the
  row (`store/station_store.py`, `_row_to_threshold`), so one `calculated` row without it would raise for that station
  and break station detail, alerts, skill and the overview.
- Migration: add `'calculated'` to the `station_thresholds.source` CHECK (`db/metadata.py`). No new columns: the
  method and uncertainty go into the one-off command's report file (as the BAFU import keeps its evidence) and into
  the level name. Fewer moving parts for a demo.
- Level name: not one of the four BAFU names. Suggested: "Calculated 10-year (daily mean)".
- The public page shows the row's `source`, so "calculated, not an official BAFU level" needs no new API field.

## Downstream effects (checked against the code by the reviewer)
- Observation alerts (`services/observation_alert_checker.py`) read every threshold row regardless of source. Add a
  one-line filter that skips `calculated` rows there. Forecast alerting matches the configured danger-level names, so
  the custom level name is ignored; add the same skip where thresholds are collected in `run_forecast_cycle` only if
  a test shows it is needed.
- Skill reads all rows, and each score already records `threshold_source`, so calculated levels are distinguishable
  with no extra work. Reports that display it will show them separately.

## Open questions for the owner and hydrologist
1. Acceptance ratio (step 5) and the 90 % day-coverage rule.
2. (Settled) all stored values are used. No failed or rejected discharge values are stored for BAFU
   stations (2026-12-19); 861 are suspect (the flag groups I inspected were all the rate-of-change rule; I did not tally every flag). Peaks flagged suspect by that
   rule are included. See the separate QC-width finding below.

## Not in this plan
Re-training backup models, recalculating climatology and hindcasts, or onboarding official levels.

## Separate finding: the discharge QC rules can flag flood rises (2026-12-19, read-only)
Stored BAFU discharge: 4.31 M passed, 0.45 M raw (unchecked), 4.8 k unchecked, 861 suspect, none failed.
The suspect ones I inspected are all `rate_of_change` (limit 50 m³/s per 10-minute step, the same for every
station). Among each station's highest 0.1 % of values, 48 are suspect, about 55 times the base rate, so the
rule hits flood rises on the large rivers. Values are kept, but review routes hide suspect numbers.
Recommendation (owner decision, separate change; QC is another agent's area): scale the limit by station size
or raise it for BAFU discharge, and check `spike` and `gross_outlier` (5 sigma) the same way.

## Trial of the acceptance ratio (2026-12-19, daily means, all stored values, 5000 resamples, seed 1)
| Station | Years | 10-year level (m³/s) | 5 % to 95 % | Ratio |
|---|---|---|---|---|
| 2068 | 29 | 854 | 696 to 1011 | 0.37 |
| 2078 | 40 | 49 | 38 to 57 | 0.39 |
| 2185 | 40 | 47 | 43 to 51 | 0.19 |
| 2282 | 40 | 0.3 | 0.2 to 0.3 | 0.21 |
| 2283 | 40 | 0.3 | 0.3 to 0.4 | 0.22 |
| 2352 | 40 | 50 | 41 to 60 | 0.39 |
| 2403 | 40 | 88 | 75 to 119 | 0.50 |
| 2446 | 37 | 293 | 271 to 303 | 0.11 |
| 2447 | 38 | 90 | 75 to 108 | 0.37 |
| 2462 | 22 | 109 | 98 to 141 | 0.39 |
| 2488 | 36 | 129 | 103 to 164 | 0.47 |
| 2491 | 35 | 34 | 32 to 37 | 0.16 |
| 2613 | 26 | 3438 | 3045 to 4390 | 0.39 |
All 13 fall between 0.11 and 0.50. A limit of 0.6 accepts them all and still rejects a station whose range is
more than half its value wide; 1.0 would accept almost anything. The bootstrap of an empirical 90 % quantile
understates the uncertainty of short records (22 years rests on the top 2 or 3 values), so do not go looser.

## Data to check before computing
- 2282 and 2283: the 10-year daily-mean level is 0.3 m³/s but the stored maxima are 156 and 192 m³/s. Either
  the streams are tiny and a few spikes dominate, or there is a unit problem (litres per second shown as
  m³/s, as found at 2251 and others). Check first.
- 2079: maximum 0.9 m³/s against 72 at its sibling 2078.
