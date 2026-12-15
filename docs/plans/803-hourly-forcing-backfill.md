---
status: DRAFT   # rewritten 2026-12-15 to the reuse route (owner: reproducible workflows, no custom scripts, reuse the fine-tuning workflow); not reviewed; only the orchestrator sets READY
created: 2026-12-15
plan: 803
title: Hourly basin-mean precipitation and 2 m temperature for the past, as a stored forcing source
scope: One new `historical_forcing` source, written by a tested CLI from open MeteoSwiss station files and read by the existing configured fine-tuning. No new table, no ICON, no request to MeteoSwiss, nothing before 2018.
depends_on: [800 M0]
blocks: [806]
related: [800, 802, 805, 252]
open_decisions: [D1, D2]
source: Plan 800 M2b. Owner rule 2026-12-11: open data only. Owner 2026-12-15: side line, minimal; "reuse the fine-tuning workflow, I need reproducible workflows, not custom scripts".
---

# Hourly forcing for the past (Plan 800 M2b), as a normal stored source

**Goal:** hourly basin-mean precipitation and 2 m temperature for the Swiss BAFU gauge basins from 2018, stored like the daily MeteoSwiss series, so `config/examples/fine-tuning.toml` can name it (`data.weather_source`) and the configured fine-tuning reads it unchanged. Conditional: only needed if the owner wants fine-tuning (D1).

## Facts (public pages and files, probed 2026-12-15)

- **Source:** `ch.meteoschweiz.ogd-smn` (158 stations; hourly `rre150h0` precipitation, `tre200h0` 2 m temperature) and `ch.meteoschweiz.ogd-smn-precip` (precipitation only). CC BY 4.0, credit "Source: MeteoSwiss". Per station `historical` decade files and `recent`; `now` unused. Sequential, paced, resumable (one download stalled 6 minutes).
- **Stamps** (`opendatadocs.meteoswiss.ch/general/download`): UTC, hourly stamp = **end** of the interval. Before 2018 the hourly window differs (hourly equals the daily value on 100 % of days from 2018-01-01, 68-88 % wrong before; T1 result). **Start 2018.** No open hourly grid exists (RhiresD/TabsD are daily; the CombiPrecip archive is on request).
- **Caveat with every result:** few stations above 1500 m (27 smn, 24 precip-only), snow under-catch, no altitude term for precipitation, smoothed hourly timing; border basins lack foreign stations. Serving is ICON, so the train/serve gap of Plan 800 stays.
- **Unverified:** Terms of Use text; whether `tre200h0` is a true mean in early 2018; whether `pyproj` (only transitive via `rioxarray`) is in the worker image.

## Route (checked against the code 2026-12-15)

`historical_forcing` already stores reanalysis-like series (key: station, source, version, valid_time, parameter, spatial_type; `db/metadata.py:960-1017`, `store/historical_forcing_store.py`). Fine-tuning reads it only through `select_reanalysis_source` (`adapters/hybrid_reanalysis_factories.py:98-123`) and records source, version, dates and a row hash in the candidate receipt (`services/fine_tuning_evidence.py:57-140`), so a run is reproducible from the store.

1. **Source tag:** `ForcingSource.METEOSWISS_STATION_HOURLY = "meteoswiss_station_hourly"` plus attribution (`types/forcing_sources.py`). **Not** added to `_PRIORITY_CHAINS` (`hybrid_reanalysis_factories.py:38-55`), so hybrid and every daily consumer never read it.
2. **Rows:** one per gauge station and hour; parameters `precipitation` (mm per hour) and `temperature` (degC); `spatial_type=basin_average`, no band or member; `value` is NOT NULL, so a missing hour is an absent row. **`valid_time` = interval START (end stamp minus 1 h)**, the convention of the stored daily rows (D 00:00 = day D) and what `resample_to_time_step` buckets on (`services/training_data.py:385`): an end-stamped store would put each 3-hour bin's last hour into the next bin. This replaces the earlier "end-stamped, no shift" line; which label the model expects is a Plan 805/806 timing review (`model-onboarding.md:207`). `version` = content hash, as `meteoswiss_open_data_reanalysis.py` does.
3. **Code, same split as the existing backfills** (`scripts/backfill_meteoswiss_history.py` + `services/reanalysis_backfill.py`; `scripts/backfill_era5_land_history.py` + `services/era5_land_backfill.py`): adapter `adapters/meteoswiss_station_hourly.py` (STAC listing, paced download, checksum, parse), service `services/hourly_basin_forcing.py` (interpolation of item 6, pure; basin polygon and `elev_mean` read from `BasinStore`, so no export step and no parquet), CLI `python -m sapphire_flow.cli.backfill_hourly_forcing` (dry run by default, `--apply`, idempotent through the unique key; the style of `cli/load_station_observations.py`). Run with `docker compose run` in the worker image, as the MeteoSwiss backfill is. About 450 lines plus tests, one PR.
4. **Reader:** `FineTuningWeather.METEOSWISS_HOURLY` (`types/fine_tuning.py:15-19`), one branch in `select_reanalysis_source` returning `PerSourceStoreReader(source=METEOSWISS_STATION_HOURLY)`, and the literal in the `train_models.py:717` cast. `PerSourceStoreReader` ignores the binding name and needs only the gauge's existing REANALYSIS binding. `DeploymentConfig.reanalysis_source` (`config/deployment.py:300`) is untouched, so operations never read the new source. About 10 lines plus a test.
5. **Daily consumers are safe (grep):** every read passes an explicit source (`PerSourceStoreReader`, `StoreBackedReanalysisSource`, hybrid chain by enum, `services/validation_gate.py:372`, `era5_land_validation.py:397`). `HybridForcingSource` queries only the sources in its chains, so its "two sources, no chain" error cannot fire. Source-blind code is aggregate only: dashboard counts (`api/routes/dashboard.py:85-113`) grow, and `fetch_station_summary` lists the new source per parameter.
6. **Interpolation (fixed, not tuned):** sample points = 5 km grid inside the basin plus always `representative_point()`; inverse-distance-squared over the 8 nearest stations of the variable's own set (precipitation: smn + precip-only; temperature: smn only); temperature moved to the basin's `attributes['elev_mean']` with -6.5 K/km (basin without it: precipitation only, flagged); an hour with fewer than 3 stations present is absent; nothing is filled.

**Known hazard, not solved here:** `resample_to_time_step` sums a partial bucket (`training_data.py:366-372`), so a 3-hour bin with two stored hours comes out silently low. Plan 806 or 805 A4 needs a complete-bucket rule for hourly-to-3-hour binning (as `scripts/m3_core.py` `bin_hourly_to_3h` has). Volume: about 40 gauges x 8 years x 8760 h x 2 parameters = 5.6 M rows (my estimate; the mini DB is 336 GB).

## Tasks

```json
{ "T1": [], "T2": ["T1"], "T3": ["T2"] }
```

**T1 Probe (done, below).** **T2 Code, tests first:** Windows-1252 file with an empty field; bad checksum; truncated file; decade file with legacy rows cut at 2018-01-01 01:00 end stamp; hole between files fails; basin smaller than the grid still returns values; constant and altitude-linear fields recovered; dropped station renormalises; fewer than 3 stations gives no row; start-stamp shift; a rerun writes nothing new; the new `weather_source` value returns only the new source and the hybrid source returns none of it. One PR, patch bump, one independent review, owner merges. **T3 Run on the mini** (owner's go, `--apply`) and print: annual basin precipitation against stored RhiresD per gauge and altitude class (window: end stamps D 07:00 to D+1 06:00), daily mean temperature against TabsD (bias, RMSE), valid share per gauge and year, one 3-hour bin checked by hand. The owner judges; if the median annual ratio is outside 0.8 to 1.25 or clearly worse above 1500 m, rescaling to RhiresD is a follow-up, not built now.

## Not now

Hours before 2018; rescaling to RhiresD; tuned interpolation; a Prefect flow or schedule (one-off backfill, the CLI is enough); a CombiPrecip collector; ICON-side changes.

## Owner decisions

- **D1. Build this at all?** Only to fine-tune. Recommendation: approve T2 only on your word that you want fine-tuning; Plan 806 also needs 805 A1-A4 and A6, which are much larger.
- **D2. Keep the hours in the database (about 5.6 M rows) instead of files?** The existing fine-tuning workflow can read only the database. Recommendation: yes.

## T1 result (2026-12-15)
Public part (5 stations: BER earlier; SAE high 2501 m, LUG 273 m, GVE 411 m, LTB precip-only): hourly end-stamped sums equal the daily value on 100 % of days from 2018-01-01 to 2022 (difference 0.000 mm), and mismatch on 68-88 % of days per year before; no station matches before the last days of 2017. "Start 2018, nothing earlier" holds. Licence CC BY 4.0, credit "Source: MeteoSwiss"; no numeric rate limit, but "excessive use ... high-frequency downloading of the same content" is prohibited: sequential, paced, skip finished files; one download stalled for 6 minutes, so use timeouts and resume. Metadata: smn 158 stations, precip-only 142 (not 141), all with altitude (`station_height_masl`) and LV95 coordinates; cp1252, `;`. A precip-only decade file is about 1 MB, a full-station one about 11 MB.
Mini database (read-only): 187 BAFU basins, all with `attributes['elev_mean']` (476 to 2929 m; the plan's earlier key name was wrong) and band geometries; 17 are under 25 km2 (smallest 0.6 km2), so the representative point is needed. Stored daily series, all at 00:00 UTC: `meteoswiss_rhiresd` (final, 1981 to 2026-11-30), `meteoswiss_rprelimd` (preliminary, 2026-06 to 2026-12-13), `meteoswiss_tabsd` (to 2026-12-13), about 182-186 basins each, plus `camels-ch` 1981-2020. Not decidable from the database: border basins (use the nearest-station distance rule in T2).
