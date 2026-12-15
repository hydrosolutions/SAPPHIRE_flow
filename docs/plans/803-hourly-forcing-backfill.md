---
status: DRAFT   # minimal rewrite 2026-12-15 (owner: side line, minimal solution, no over-engineering); reviewed against that bar, review fixes applied (final text not re-read by the reviewer); only the orchestrator sets READY
created: 2026-12-15
plan: 803
title: Hourly basin-mean precipitation and 2 m temperature for the past, from open MeteoSwiss station data
scope: One operator script. Not a Prefect flow, not a store or schema change, not ICON, nothing that needs a request to MeteoSwiss, nothing before 2018.
depends_on: [800 M0]
blocks: [806]
related: [800, 802, 805, 252]
open_decisions: [D1]
source: Plan 800 M2b. Owner rule 2026-12-11: open data only, no data requests to MeteoSwiss. Owner 2026-12-15: side line, minimal solution.
---

# Hourly forcing for the past (Plan 800 M2b), minimal

**Goal:** one script that turns the open SwissMetNet hourly station files (2018 on) into hourly basin-mean precipitation and 2 m
temperature for the Swiss BAFU gauge basins, good enough to fine-tune the sub-daily model, and no more.

This is conditional work: M3 graded A (floods undecidable), so nothing here is needed unless the owner wants fine-tuning (D1).

## Facts (public pages and files, probed 2026-12-15)

- **Source:** `ch.meteoschweiz.ogd-smn` (158 stations; hourly `rre150h0` precipitation total in mm and `tre200h0` 2 m temperature hourly mean in degC) and `ch.meteoschweiz.ogd-smn-precip` (141 stations, hourly precipitation only). CC BY 4.0, credit "Source: MeteoSwiss". Per station: `historical` decade files and `recent` (1 January to yesterday). The `now` file is not used. No numeric rate limit, but "excessive" load is not allowed.
- **Format and stamps** (`opendatadocs.meteoswiss.ch/general/download`): UTC; hourly and 10-min stamps are the **end** of the interval ("16:00 = 15:10 to 16:00"); CSV semicolon, decimal point, Windows-1252, `dd.mm.yyyy HH:MM`, missing = empty field.
- **Before 2018 hourly values use another window** ("calculated differently based on the SYNOP schedule": 16:00 covers 15:50 to 16:40). Check at station BER: summing hourly values over end stamps D 07:00 to D+1 06:00 reproduces the daily `rre150d0` (06:00 to 06:00) on every day of 2018 and 2019 and 2020-2022, but only 74 to 86 % of days per year in 2010-2017. **So: start 2018, nothing earlier.**
- **No open hourly grid:** RhiresD and TabsD are daily only (stored by us as basin means; RhiresD day D = 06:00 to 06:00 UTC, TabsD = 00:00 to 24:00 UTC, stored stamp D 00:00, Plan 252). CombiPrecip hourly is open for 14 days only; its archive is on request (excluded).
- **Network:** about 136 smn stations with hourly precipitation from 2016; only 27 smn and 24 precip-only stations stand above 1500 m (counts from the inventory CSV, ours).
- **Unverified:** the Terms of Use text; whether `tre200h0` is a true mean in early 2018.

## Caveat (stated with every result)

High catchments are under-represented: few stations above 1500 m, snow under-catch, and precipitation has no altitude term, so plain
interpolation is dry-biased there. Hourly timing is smoothed, peak intensity too low. Border basins have no foreign stations. Serving is ICON, so the train/serve gap of Plan 800 stays.

## Design (one script, `scripts/backfill_hourly_forcing.py`)

- `export-basins` (worker image, **read-only** DB): basin polygons in LV95, mean basin altitude inputs (see rule below), and the stored daily RhiresD/TabsD basin values for the same period, written to a small parquet folder. `build` (plain files; polars, numpy, httpx, shapely, pyproj, pyarrow, structlog) does the rest, because the mini host cannot install the private dependencies (Plan 802).
- Download: list each station's files from its STAC item (never build file names), fetch `historical` and `recent` one at a time, paced; verify each file once (parses, has rows, matches the STAC checksum after stripping its `1220` multihash prefix); keep only the two columns; delete the raw file. **Drop rows with `valid_time_utc` up to and including 2018-01-01 00:00 UTC** (first kept hour 2018-01-01 01:00): the `2010-2019` decade file holds legacy-window hours. **Fail loudly if consecutive files of a station leave a hole** (print the first and last stamp per station). A rerun skips files already done. Also download the station metadata files (`ogd-smn_meta_stations.csv` and the precip-only equivalent: LV95 coordinates, altitude).
- **Interpolation (fixed, not tuned):** sample points = a 5 km grid inside each basin **plus always one `representative_point()`** (not the centroid, which can fall outside a concave basin), so small basins are covered; each point takes inverse-distance-squared weights from its 8 nearest stations **of the variable's own station set (precipitation: smn + precip-only; temperature: smn only)**; basin weights are the normalised sum. Temperature: every station value is moved to the basin's mean altitude with a fixed -6.5 K/km, then weighted. **Mean altitude rule:** `attributes['elev_mean']` if present, else the area-weighted mean of the band midpoints (`basin_package.py` `min_elevation_m`/`max_elevation_m`/`area_km2`), else the basin is flagged: precipitation is kept and `t2m_c` is null. Precipitation: weighted mean. Stations with an empty value drop out and the weights renormalise; **an hour with fewer than 3 stations present is null.** Nothing is filled from another hour, station or the daily value.
- **Time:** output hourly, UTC, end-stamped (`valid_time_utc` t holds (t-1 h, t]), as the ICON archive and `scripts/m3_core.py`; no shift. The model's 3-hourly and CET-day bins come from `m3_core.bin_hourly_to_3h` and `bin_to_cet_days` (the script renames columns to `valid_time`, `precip`, `t2m`); a bin with any null hour is null.
- **Output:** mini host `~/bafu_forcing/basin_hourly/<station_code>.parquet` (`valid_time_utc, precip_mm, t2m_c, n_stations_p, n_stations_t`) and `manifest.json` (files, bytes, checksums, rows, attribution). Outside the database and Docker volumes, like Plan 802's `~/bafu_hourly`. 40 gauges from 2018 are about 3 M rows, **under 100 MB**. Transfer is about 3.5 GB, transient (the `2010-2019` decade file must be fetched whole; BER's is 12.5 MB, a precip-only file about a fifth of that). Abort if free space on the target is under 20 GiB.

## Tasks

```json
{ "T1": [], "T2": ["T1"], "T3": ["T2"] }
```

One PR, patch version bump, one independent review, owner merges; running on the mini needs the owner's go-ahead.

**T1 Probe and export (needs the owner's approval of read-only DB access, D1).** Repeat the BER stamp check at 3 more stations (one high, one precip-only) and note the first date from which hourly equals daily (expected 2018-01-01; a station that differs starts later). Export the basin inputs; confirm the stored RhiresD/TabsD stamp (D 00:00); read the Terms of Use. List border basins and any basin without an altitude (flag them, do not guess). **Gate:** answers written here.

**T2 The script, tests first.** Fixtures: a Windows-1252 file with an empty field; a bad checksum; a truncated file; a basin smaller than the grid still returns values; a decade file with legacy rows is cut at 2018-01-01 01:00; a hole between files fails; a basin without altitude gives precipitation and null temperature; a constant field returns the constant; a field linear in altitude is recovered; a dropped station renormalises; fewer than 3 stations gives null; end stamps land in the right 3-hourly bin at a bin boundary. **Gate:** green.

**T3 Run on the mini and check.** 40 gauges, 2018-01-01 to the last day of `recent`. Print the following; the owner judges (no pass/fail thresholds are invented here):
1. **Daily check:** annual basin precipitation total over stored RhiresD (days with 24 valid hours and a RhiresD value; window = end stamps D 07:00 to D+1 06:00), per gauge, grouped by basin altitude; daily mean temperature against TabsD (window D 01:00 to D+1 00:00; bias, RMSE). Not CET days.
2. One 3-hourly bin at one gauge checked by hand (hours, stamps, unit); valid share per gauge and year.

Already decided: if the median annual precipitation ratio in check 1 is outside 0.8 to 1.25, or clearly worse above 1500 m, rescaling to RhiresD is added as a follow-up; it is not built now.

## Not now (each returns only on its trigger)

- Hours before 2018, 10-minute rebuild, per-station switch dates, a definition type: the owner wants more than 8 years of history.
- Rescaling hourly precipitation to RhiresD day totals, with its edge cases and diagnostics: check 1 fails its rule.
- Tuning K, radius, power or lapse rate by leave-one-out per altitude class: check 1 or 2 shows a temperature bias above about 1.5 degC.
- A multi-gate exit with thresholds: the results will be quoted outside the team.
- A reader in `adapters/` and a service in `services/`: a second consumer or a scheduled flow needs it.
- Conditional requests and manifest hashing beyond the one verification: the host throttles us.
- A CombiPrecip collector (open for 14 days only) for the 2027 season: the owner wants a better precipitation record; a separate small plan.
- Storing the series in the database or serving it through the API: Plan 805 Route A needs it online.

## Owner decision

- **D1. Build this at all?** It is only needed to fine-tune. Recommendation: approve only T1 now (including read-only access to the mini's database), and start T2 on your word that you want fine-tuning.

## T1 result (2026-12-15)
Public part (5 stations: BER earlier; SAE high 2501 m, LUG 273 m, GVE 411 m, LTB precip-only): hourly end-stamped sums equal the daily value on 100 % of days from 2018-01-01 to 2022 (difference 0.000 mm), and mismatch on 68-88 % of days per year before; no station matches before the last days of 2017. "Start 2018, nothing earlier" holds. Licence CC BY 4.0, credit "Source: MeteoSwiss"; no numeric rate limit, but "excessive use ... high-frequency downloading of the same content" is prohibited: sequential, paced, skip finished files; one download stalled for 6 minutes, so use timeouts and resume. Metadata: smn 158 stations, precip-only 142 (not 141), all with altitude (`station_height_masl`) and LV95 coordinates; cp1252, `;`. A precip-only decade file is about 1 MB, a full-station one about 11 MB.
Mini database (read-only): 187 BAFU basins, all with `attributes['elev_mean']` (476 to 2929 m; the plan's earlier key name was wrong) and band geometries; 17 are under 25 km2 (smallest 0.6 km2), so the representative point is needed. Stored daily series, all at 00:00 UTC: `meteoswiss_rhiresd` (final, 1981 to 2026-11-30), `meteoswiss_rprelimd` (preliminary, 2026-06 to 2026-12-13), `meteoswiss_tabsd` (to 2026-12-13), about 182-186 basins each, plus `camels-ch` 1981-2020. Not decidable from the database: border basins (use the nearest-station distance rule in T2).
