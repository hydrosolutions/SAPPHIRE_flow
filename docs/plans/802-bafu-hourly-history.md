---
status: DRAFT
created: 2026-12-11
plan: 802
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
  level), `Q` (discharge), `WT` (water temperature). A month holds more than one series per station
  (`ts_name` `StundeMittel` and `StundeMittel_01`, and rows with empty `release_state`): which one is the
  official series is **not yet known** (T1).
- Timestamps: Plan 800 M0 item 3 says UTC interval start, but Plan 804 T1 measured that BAFU's own forecast
  and measured series stamp the **interval end**. The bulk-file convention is therefore **unverified** and is
  checked in T1 against the stored 10-minute readings before any output is used. Licence: open with source attribution.
- Hourly history for all stations ≈ 1.4 GB total, discharge only is much less.

## Design

- `scripts/backfill_bafu_hourly.py` (operator script, like `scripts/backfill_meteoswiss_history.py`),
  `uv run` only, structlog, no stores written.
- Input: station list (the 40 BAFU-forecast river gauges plus any extra codes passed in), month range.
- Output on the mini under `/data/bafu_hourly/` (own folder, not inside the forecast or observation
  archives): `q_hourly/<station_no>/<yyyy>.parquet` with `station_no, valid_time_utc (interval start),
  value_m3s, ts_name, release_state, source_file`. One download manifest (file, bytes, sha256, rows) so a
  rerun skips what is complete and a changed file is detected.
- Polite: sequential downloads, small pause, honours the published limits; retries with backoff on 5xx.
  A month that returns 404 is recorded as missing, never silently skipped.
- Missing hours stay missing. Nothing is interpolated or filled.
- Series choice (decided in T1, then written here): one rule picks exactly one series per station and hour;
  rows from the other series are kept in a separate column or file, never merged.
- **Levels table** (`/data/bafu_hourly/event_levels.parquet`), produced by a second command:
  per gauge and per grid (hourly, 3-hourly mean, daily mean) the 95th percentile of discharge computed
  strictly before a `--cutoff` date (default 2026-07-01), with record length in years and the share of
  missing hours. Gauges under 5 years of record are listed with the reason.
- The units are m³/s; the BAFU forecast archive and observation store units are checked against these in T1
  (a known unit suspicion exists for three stations, see the project memory note about 2251/2206/2414).

## Tasks

T1 Probe, no code merged: download one month for three stations from three decades; compare the bulk
timestamps with the 10-minute store (start or end of interval); settle which
`ts_name`/`release_state` is the official hourly series; confirm Q units against the live observation
store for the same hours; count the months that exist per year. **Gate:** series rule and units written
into this plan.

T2 The download-and-parquet command with the manifest, plus tests on small gzip fixtures (a month with
two series, a missing month, a rerun that skips complete months, a changed file, a station with no Q).

T3 The levels command, with tests on synthetic series with a known 95th percentile, a gauge with too short
a record, a cut-off inside the data.

T4 Run on the mini for the 40 gauges, 1974 to the latest complete month. **Gate:** per-gauge record length
and missing share printed; the levels table exists; three gauges spot-checked against the BAFU website.

## Out of scope

LINDAS adapter changes, 10-minute data, water level, any database write, a Prefect flow (a periodic top-up
is a later plan if the evaluation proves useful), serving results through the API.

## Risks

- Series ambiguity in the files (two `ts_name` values). T1 settles it before any output exists.
- Interval-start means differ from LINDAS instantaneous points: both are labelled, never mixed in one score.
- The mini volume is 93% full: output is a few hundred MB. Check free space first, abort below 20 GiB.
- Revision: older months may have been revised by BAFU. The manifest hash shows it on a rerun.

## Delivery

One PR (script, tests, docs), patch version bump, one independent review. The run on the mini is manual
and needs the owner's go-ahead for writing files there.
