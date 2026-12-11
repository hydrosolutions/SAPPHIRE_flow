---
status: READY   # set by the orchestrator 2026-12-11 after independent reviews of the exact text (four rounds)
created: 2026-12-11
plan: 802
implementation: T2+T3 on branch feat/802-bafu-hourly (scripts/backfill_bafu_hourly.py; services/bafu_hourly.py, services/bafu_event_levels.py; tests/unit/services/test_bafu_*.py). T4 run 2026-12-11 (see T4 results). Levels table = scoreboard `score --levels` columns plus record_years, valid_share, n_values; `levels --truth-out` writes the end-stamped hourly table for `scoreboard extract levels --truth`.
title: BAFU hourly discharge history from the open bulk files, and per-gauge event levels
scope: One operator script that downloads BAFU's open monthly hourly files, keeps discharge (Q) for the river gauges we care about, writes a parquet archive on the Mac mini, and derives a small per-gauge table of event levels (95th percentile of hourly discharge from the record before a given cut-off date). Not the live observation feed (stays on LINDAS), not 10-minute data, not water level, not a Prefect flow, not a store or schema change.
depends_on: []
blocks: [804 T6, 800 M3]
related: [800, 804]
open_decisions: []
source: Plan 800 M2a. M0 found the bulk files need no credentials. Plan 804 needs event levels from a record before the evaluation window.
---

# BAFU hourly history (Plan 800 M2a)

## Why

Plan 804's flood-event scoring needs each gauge's own 95th-percentile discharge from years of data
before the evaluation window. The stored measured record on the mini may be short (Plan 804 T1 measures
it). BAFU publishes the whole hourly record as open monthly files. Hourly discharge also feeds fine-tuning
later (Plan 800 M4) and the 2021+ clean test windows for global models.

## Facts (measured 2026-12-11)

- URL: `https://data.bafu.admin.ch/download/water/observations/live/data/<yyyy>/water_observations_<yyyy>_data_1hour_mean_<yyyymm>.csv.gz`.
  No credentials. 1980-01 and 2025-06 download fine (HTTP 200); one month is about 2 MB.
- Columns: `station_name, station_latitude, station_longitude, parameter_name, ts_name, unit_name,
  unit_symbol, station_no, station_id, timestamp, value, release_state`. Parameters seen: `W` (water
  level), `Q` (discharge), `WT` (water temperature). `unit_symbol` is spelled `m3/s` or `m³/s`.
  Probed by the reviewer on 1974-01 and 2025-06: 233 and 210 stations with Q; 2085 and 2414 are absent from
  1974-01 (so the record start differs by gauge); `StundeMittel_01` appears for one station in 2025-06;
  `release_state` is 3, 2 or empty; **duplicate (station, timestamp) rows exist within one series**
  (one real value and one NaN row; station 2206 has three rows per hour in 2025-06); negative Q values
  occur (412 rows in 2025-06). Station 2251, 2206 and 2414 have tiny discharges in 2025-06 (max 2.8, 0.39
  and 0.84 m³/s). **Resolved 2026-12-11 by cross-check:** BAFU's open-data API and bulk files state m³/s
  and give small values (API, last 72 h: 2251 0.024, 2252 0.05, 2206 0.015, 2414 0.40 m³/s on average); our
  stored LINDAS-derived values for the same hours are about 1000× larger (2206: stored 15.0 vs API 0.015;
  2414 at 2026-12-10 23:00: stored 2284.7 vs API 2.293). So **LINDAS delivers litres per second for these
  stations while labelling them m³/s: a LINDAS error**, and the bulk/API history is the correct unit. The
  LINDAS `isLiter` flag cannot tell them apart (it is set on all river observations) and BAFU has not
  responded about it. None of the four is among the 40 BAFU-forecast gauges, so Plan 804 is unaffected;
  the history script keeps the files' m³/s as they are.
  **Confirmed on the hydrodaten website the same day:** station pages 2206, 2414 and 2251 show discharge in
  **l/s** (2206: 15 l/s at 11.12.2026 10:10, equal to our stored 15.0; 2251: 24 h mean 27 l/s, our store
  27.6). So LINDAS passes the website's l/s numbers on under an m³/s label.
- `station_no` is an integer (for example 2085). The mapping to our station codes is not assumed (T1).
- Timestamps (see T1 and the output schema below): Plan 800 M0 item 3 says UTC interval start, but Plan 804 T1 measured that BAFU's own forecast
  and measured series stamp the **interval end**. The bulk-file convention is therefore **unverified** and is
  checked in T1 against the stored 10-minute readings before any output is used. Licence: open with source attribution.
- Hourly history for all stations ≈ 1.4 GB total, discharge only is much less.

## Design

- `scripts/backfill_bafu_hourly.py` (operator script, like `scripts/backfill_meteoswiss_history.py`),
  `uv run` only, structlog, no stores written.
- Input: station list (the 40 BAFU-forecast river gauges plus any extra codes passed in), month range.
- Output on the mini under `/data/bafu_hourly/` (own folder, not inside the forecast or observation
  archives): `q_hourly/<station_no>/<yyyy>.parquet` with `station_no, raw_timestamp_utc (exactly as in the file),
  value_m3s, ts_name, release_state, qc_flag, source_file`. The raw stamp is stored untouched; a manifest
  field `stamp_convention` (start or end, decided in T1) is applied once when the levels and any later
  consumer read the data, never by editing the stored stamp. One download manifest (file, bytes, sha256, rows) so a
  rerun skips what is complete and a changed file is detected.
- Polite: sequential downloads, small pause, honours the published limits; retries with backoff on 5xx.
  A month that returns 404 is recorded as missing, never silently skipped.
- Missing hours stay missing. Nothing is interpolated or filled.
- **Cleaning rule (written down in T1 from the data, then fixed here):** drop NaN rows, then keep one row
  per (station, timestamp): the preferred `ts_name`, then the preferred `release_state`; rows removed are
  counted in the manifest. Negative Q and other sentinels become missing with `qc_flag` set, and counts are
  printed. This is the minimum QC; the live pipeline's rules are not re-run on history.
- Disk: before each run the script checks free space on the **target path** and aborts below 20 GiB. The
  volume was 93% full; the check must fail loudly. Delay between downloads 1 s, retry cap 3 with backoff.
  Each file is verified (gzip CRC, at least one row) before its manifest entry is written. A changed
  file on rerun is re-downloaded and replaced, and the old hash is kept in the manifest. "Latest complete
  month" means the last month before the current UTC month.
- Series choice (decided in T1, then written here): one rule picks exactly one series per station and hour.
  Rows not chosen (other `ts_name`, other `release_state`, NaN twins) are not kept in the parquet; they are
  only counted per station and month in the manifest. T1 names the preferred `ts_name`/`release_state` and
  lists every sentinel value found before T2 tests are written.
- **Levels table** (`/data/bafu_hourly/event_levels.parquet`), produced by a second command:
  per gauge and per grid (hourly, 3-hourly mean on UTC blocks, UTC-day mean) the 95th percentile of
  discharge computed strictly before a `--cutoff` date (default 2026-07-01), with the stamp convention
  applied so that grids match Plan 804 (end-stamped: the value stamped t is the mean over (t−1 h, t]; the
  bulk files are start-stamped, so one hour is added, see T1 results). Record length in years and share of missing hours are printed. A gauge is **excluded**
  (listed with the reason) if it has under 5 years of record before the cutoff or under 80% valid hours
  in them. Day means need all 24 valid hours; 3-hour blocks all 3.
  **Membership (interval-end stamps, if T1 confirms):** the value stamped t covers (t−1 h, t]. UTC day D
  holds the stamps D 01:00 … D+1 00:00; the 3-hour block ending at 03:00 holds stamps 01:00, 02:00, 03:00.
  If T1 finds interval start the same rule is written with stamps D 00:00 … D 23:00. Reading across month
  files is done on the stamps after loading all months, so the 00:00 stamp on the 1st (end convention
  belongs to the previous day) is taken from whichever month file holds it; a missing neighbouring month
  makes that day invalid.
- The units are m³/s (the four litre-per-second stations were resolved above and need no handling here).

## Tasks

T1 Probe, no code merged: download one month for three non-hydropeaking stations from three decades;
compare the bulk timestamps with the stored 10-minute readings for the overlap (start or end of interval,
as in Plan 804 T1) and record which month file holds the 00:00 stamp on the 1st; settle the series
(one `ts_name` and `release_state` choice, applied consistently, not mixed hour by hour), duplicate and
negative-value rules and list every sentinel value; set the numeric tolerance used by T4 for hourly
agreement with the store; map `station_no` to our station codes for the 40 gauges (**gate: all 40 mapped or
listed as unmapped**); count the months that exist per year. **Gate:** all rules, the tolerance and the
stamp convention written into this plan.

T2 The download-and-parquet command with the manifest, plus tests on small gzip fixtures (a month with
two series, a duplicate row with a NaN twin, a negative value, both unit spellings, a missing month, a
truncated gzip, a rerun that skips complete months, a changed file, a station with no Q). Plain
`structlog`, no database or API logging setup.

T3 The levels command, with tests on synthetic series with a known 95th percentile, a gauge with too short
a record, a cut-off inside the data.

T4 Run on the mini for the 40 gauges, 1974 to the latest complete month. **Gate:** per-gauge record length
and missing share printed; the levels table exists; the levels table and counts compared with the stored 10-minute record on the overlap period for three
gauges (hourly values agree within the T1 tolerance).

## T1 results (2026-12-11, measured; probe only, nothing written)

- **Bulk and API stamps mark the interval START** (value at t = mean over [t, t+1 h), UTC). Against the stored
  10-minute readings at gauges 2016, 2018, 2085 (675 hours): start convention median 0.54%, p95 2.1%; end
  convention median 1.5%, p95 25.8%. The live API equals the December bulk file in 72 of 72 hours per
  gauge. **This differs from the BAFU forecast and its Measured trace, which stamp the interval END**
  (Plan 804 T1). Rule: the stored parquet keeps the raw start stamp; consumers that need the Plan 804
  convention add one hour (bulk stamp t is end-stamp t+1 h). With that, UTC day D holds the end-stamps
  D 01:00 … D+1 00:00, which are exactly the start-stamps D 00:00 … 23:00, so a day never spans two month
  files (the 00:00 stamp on the 1st is in that month's own file).
- **Series:** use `ts_name` = `StundeMittel`. `StundeMittel_01` exists only for station 2602 from 2026-01 with
  identical values. `release_state` is 3 in old files and 1, 2 or empty in recent ones; on our 40 gauges no
  duplicate has two valid values. Rule: drop NaN rows, then keep one row per (station, timestamp) preferring
  `StundeMittel`. Elsewhere duplicates exist (2206 and 2319 have three rows per hour, both valid and
  different at 2319): those two are not forecast gauges and are not handled.
- **Missing values** are empty strings only; no sentinel codes (-999 etc.). **Negative Q** occurs in every
  sampled month since 1990 at small gauges (down to −66) but on none of our 40 gauges; rule stays: negative
  becomes missing with a flag. Zeros are common and valid. Units: `m3/s` and `m³/s` only.
- **T4 tolerance** (hourly agreement with the stored record, hours with at least 5 of 6 readings, per gauge):
  median ≤ 1.5%, p95 ≤ 4%, max ≤ 8%. Measured: 2016 median 0.12% p95 0.64%; 2018 0.97% / 1.18%;
  2085 0.53% / 3.7%.
- **Mapping:** all 40 forecast-gauge codes exist in our stations table and equal BAFU `station_no`
  (coordinates within 588 m; ours are rounded). All 40 are in the 2026 Q files. Old files lack some gauges
  (1974-01 misses 2085, 2205, 2289, 2457, 2473, 2494, 2602, 2634), so the record start differs by gauge and
  the 5-year rule is applied per gauge.
- **Months:** all 12 months exist for sampled years 1972–2026 (2026-12 is the live partial month, rewritten
  as it grows: only complete months are stored); 2027 returns 404; January 1970 and 1971 exist, 1968 and
  earlier do not.
- **Not measured:** the meaning of `release_state` codes; completeness of every year; whether BAFU
  revised old months (the manifest hash will show it).

## Out of scope

LINDAS adapter changes, 10-minute data, water level, any database write, a Prefect flow (a periodic top-up
is a later plan if the evaluation proves useful), serving results through the API.

## Risks

- Series ambiguity in the files (two `ts_name` values). T1 settles it before any output exists.
- Bulk and API values are hourly means with a stamp convention fixed in T1; LINDAS gives instantaneous
  points. Both are labelled and never mixed in one score.
- The mini volume is 93% full: output is a few hundred MB. Check free space first, abort below 20 GiB.
- Revision: older months may have been revised by BAFU. The manifest hash shows it on a rerun.

## Delivery

One PR (script, tests, docs), patch version bump, one independent review. The run on the mini is manual
and needs the owner's go-ahead for writing files there.

## T4 results (2026-12-11, run on the mini)

- **Where:** `/data` exists only inside the containers, so the output is on the mini host at `~/bafu_hourly`
  (79 MB parquet + manifest; `truth_hourly.parquet` 128 MB). Run from a separate checkout
  `~/bafu_hourly_run` (merged main `ebb77ad9`) with only polars, httpx, structlog and pyarrow, because the
  full environment needs private GitHub dependencies the mini cannot fetch. Anything that reads the data
  later must use the host path.
- **Download:** 1974-01 to 2026-11, 0 failed, 0 missing months, 0 gauges never seen.
- **Levels:** 40 gauges on each of the three grids (120 rows), none excluded. Record length median 52.5 years,
  shortest 2634 (13.6 years), then 2289 (31.5), 2602 (37.5), 2494 (40.2); lowest valid share 0.878.
- **Comparison with the stored 10-minute record** (November 2026, hours with at least 5 of 6 readings, gauges
  2016, 2018, 2085): median 0.17 / 0.80 / 0.49%, p95 0.68 / 1.31 / 2.83%, max 3.8 / 3.1 / 40.3%.
  2016 and 2018 meet the tolerance. 2085 meets median and p95 but fails the 8% maximum in 9 hours, all on
  2026-11-04 (00:00 to 07:00 UTC, a falling limb; the stored record has extra off-grid readings in those hours).
  Not diagnosed; likely a later correction of the stored live values, unconfirmed. 9 of about 660 hours.
