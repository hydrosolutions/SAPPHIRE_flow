---
status: READY   # set by the orchestrator 2026-12-18 after one independent review (round 1 NEEDS FIXES folded; round 2 READY-WORTHY at b635764f2 plus one verbatim wording tweak in T3(a)); owner asked for the plan 2026-12-18
created: 2026-12-18
plan: 809
title: Batch basin extraction — materialise the ICON grid once, stack the reanalysis days into one call
scope: Make the two slow basin-average extractions fast without changing what they compute. ICON forecasts (MeshBasinExtractor) read every station average from a lazy, never-loaded grid; the MeteoSwiss reanalysis (ExactExtractGridExtractor) makes one call per day. Same averaging, same output schema, same fallbacks.
depends_on: []
blocks: []
related: [087, 090, 805, 140]
open_decisions: [D2]
risk: high   # numerics on every forecast input (ICON basin means feed every NWP-driven model); equivalence tests and an independent review are the gate
source: Owner 2026-12-17/18: "why is this so slow", "can we batch-extract, one layer with all outlines". Measured on the mini 2026-12-18 (read-only investigation; image dev-bb9ad1d1, cycle 20261218T00).
---

# Batch basin extraction (Plan 809)

## Why

The 06 UTC daily forecast cycle of 2026-12-18 took 2245 s. No forecast-cycle timeout exists in code (flow decorators, `register_deployments.py`, compose); `docs/standards/orchestration.md` (shadow-offset paragraph) assumes a measured daily maximum of 85 min, so the real risk is the shadow-offset and cron spacing assumptions, not a hard limit. NWP step 2084 s: STAC walk and download 334 s, zarr archive 10 s, **extraction 1528 s** (183 stations), records and database store 212 s. The shadow run (40 stations) spent 327 s on extraction. The daily weather-history flow (06 UTC) spent 1125 s of about 19.5 min in extraction (90 extract calls = 90 files: 10 monthly files at about 85 s, 80 single-day files at about 2.9 s). Forecasting itself is fast (about 0.6 s per gauge).

## Facts (measured 2026-12-18 on the mini unless marked)

- **ICON cause is not the vectorisation, it is that the grid is never materialised.** `adapters/meteoswiss_nwp.py:1095-1104` opens the GRIB files with `chunks={}`, so the dataset stays dask-backed; `run_forecast_cycle.py:1850` passes that lazy `result_object.values` to the extractor. `MeshBasinExtractor.extract` then calls `da.isel(values=cell_idx).mean(...).values` once per station and parameter (366 times per cycle), and each call decodes the whole forecast again (0.83 s per station-parameter at 24 steps, about 4.1 s at 121 steps; production 4.17 s = 1528 s / 366). The same code on an in-memory grid takes 0.007 s per station-parameter (about 10 s for all stations, extrapolated).
- **Cell assignment is already one spatial join** (`_assign_cells`), 0.22 s for 187 stations (183 by join, 4 by the nearest-cell fallback; cells per basin min 1, median 62, max 8780). The mesh coordinates are identical across four compared cycles. A cache would save about 0.2 s: not built.
- **Method, unchanged by this plan:** ICON mesh cell centres inside the basin outline (point-in-polygon), unweighted mean with NaN skipped, nearest-cell fallback within 0.04 degrees, out-of-extent raises `ExtractionError`, an all-NaN member is dropped. No area weighting on the mesh (no cell outlines). Reanalysis keeps exactextract's area-weighted `mean`.
- **Prototype (scratch, not in the repo):** a scipy CSR indicator matrix (stations x cells) applied per time slab with NaN handled as numerator/denominator, rows built with polars. 187 stations, 2 parameters, 121 steps from the zarr: 2.06 s, peak process RSS 1.47 GB including about 0.34 GB baseline. On the lazy GRIB grid at 24 steps: 2.05 s. Equivalence on real data (14 stations incl. 4 nearest-cell and 8 single-cell stations, 121 x 21 x 2): max abs difference 3.2e-6, same NaN pattern. The existing code accumulates in float32, so it differs from a float64 reference by up to 2e-4 (largest basin, a temperature near 2-3 degC); the prototype matches float64 exactly. Not bit-identical to today's output.
- **Reanalysis (MeteoSwiss open data):** already one call over all 186 polygons, but one call per 2D slice, about 2.8 s each (90 calls = 1125 s: 10 monthly files at about 85 s and 80 single days at about 2.9 s). On a synthetic 275x359 grid with the real basins: per slice 2.68 s (matches production, so the cost is polygon coverage), 31 time bands in one call 7.9 s (0.26 s per slice), max difference exactly 0.0; coverage weights computed once (2.8 s) then applied as a sparse matrix to 31 slices 0.01 s, difference 0.0. **Unmeasured:** no real MeteoSwiss file was fetched, so the real grid and its reprojection are unverified.
- **ERA5-Land:** same extractor, called only from `scripts/backfill_era5_land_history.py` and the Nepal stack (manual): gets the fix for free through the shared class, no separate work. **Nepal IFS:** the gateway averages server-side, no extractor runs in SAP3. **Elevation bands:** stub, nothing to do.
- **Records and store (about 212 s for 930k rows):** about 208 s is the insert into `weather_forecasts` (112 GB, 4 btree indexes incl. a unique expression index), record building only 3.1 s (one executemany with ON CONFLICT DO NOTHING at `store/weather_forecast_store.py:27`; records are built by `basin_avg_to_records` near `run_forecast_cycle.py:1865`). COPY would remove driver overhead but not index cost: unmeasured 2-4x. **Out of scope of this plan** (own plan if wanted).
- **Memory:** the 24 GB worker limit applies to the mini only (`docker-compose.macmini.yml:43`; the worker uses 3.1 GB there). The base `docker-compose.yml:113` sets 8 GiB with a 4 GiB tmpfs counted inside it, so a full 6 GB load would be OOM-killed on a base-compose host.

## Decisions

- **D1 (decided, not open): no change of method.** Same cells, same unweighted mean, same fallback and failure contract. Anything that changes a forecast value beyond float noise is a defect.
- **D2 (owner, recommended yes):** accept float-noise differences. The new code accumulates in float64, so values differ from today's float32 accumulation by up to about 2e-4 (temperature degC, precipitation mm); nothing is bit-identical. Stored past forecasts are not recomputed.
- **D3 (decided):** slab by valid_time (a few steps at a time), not "load everything": a full float32 load of two parameters is about 6 GB (OOM on a base-compose host, see Memory), the slabbed prototype peaks at about 1.5 GB total process RSS. T1 carries a peak-RSS gate (below 3 GB for 187 stations, 121 steps, 21 members, 2 parameters).

## Tasks

- **T1 ICON batch extraction.** In `preprocessing/mesh_basin_extractor.py`: build the indicator matrix once per call from `_assign_cells`; for each parameter and valid_time slab, load the slab once (materialise), compute numerator and denominator products, produce means with NaN where the denominator is 0; build rows with polars. Keep the existing public `extract` signature, the `extraction.started/completed` log events with their fields, `skipped` handling, out-of-extent and dropped-member passes. Preserve exactly: row order (parameter, then member, then valid_time), member dropping across ALL parameters (not per parameter), out-of-extent raised once listing every offender, `_to_utc_datetime` applied once per valid_time (it is imported from the reanalysis module, T2). Use numpy/scipy sparse: declare scipy as a direct dependency (`uv add scipy`; today only transitive via scikit-learn), or use a numpy-only route. Tests: equivalence against a reference oracle kept in the test module that computes in float64 (grid cast before the mean), atol 1e-6 plus rtol 1e-6, on a small synthetic mesh plus one real-shaped fixture; a separate documented check shows the old float32 path stays within 5e-4 of the new output; cases: partial NaN cells, all-NaN member dropped, NaN-only-precipitation member, NaN at one step on a fallback station, single-cell basin, empty assignment -> ExtractionError, member and non-member grids, station with no basin skipped; a bounded-memory test (slab size parameter honoured). Mutation-check the NaN denominator and the slab boundary.
- **T2 Reanalysis time bands.** In `preprocessing/exact_extract_grid_extractor.py`: pass several valid_times in one `exact_extract` call as bands (xarray 3D input, dim order (valid_time, latitude, longitude)) instead of one call per slice, keeping `ops=["mean"]` and the output row schema. Handle: output columns are `band_N_mean` for 3D input (verified with exactextract 0.3.0, row order follows the polygon frame, difference 0.0 including NaN cells) but a one-slice input yields the column `mean` (code reading, not run: the single-day files hit this, test it); more than one non-spatial dim raises, so the forecast-cycle exactextract path with a member dim loops per member; bounded band chunk size (a parameter, default 31) so the ERA5 backfill does not load a whole range at once. Verify on a fixture that results equal the per-slice path exactly. Gate (T0 inside T2): fetch one real MeteoSwiss monthly file on the mini (open data, read-only), run old and new paths on 3 days and 10 stations, require max difference below 1e-9 and record the timing. Expected gain: the 10 monthly files drop from about 85 s to about 9 s each, but the 80 single-day files stay one slice per call (about 232 s), so the daily flow's extraction falls from about 1125 s to about 320 s (extrapolated). Cached coverage weights (0.01 s per slice measured on the synthetic grid) are NOT part of this plan; they need a grid-identity cache key and are a follow-up if the 320 s matters.
- **T3 Measure on the mini after deploy** (staging only): one manual daily cycle and one shadow run, record `extraction.completed` duration, total cycle duration, peak worker memory; one `ingest-weather-history` run, record flow duration. Compare against the 2026-12-18 numbers above; write the result into this plan. Also: (a) compare the new ICON extraction against the `weather_forecasts` rows the old code already stored for the same real cycle, for ALL stations, read-only (pass = same row set and NaN pattern, max abs difference <= 5e-4 from the old float32 accumulation; report the maximum); (b) time the full 121-step path on the real lazy GRIB grid (the prototype timed 24 steps there). Expected (extrapolated, not promised): ICON extraction from 1528 s to under 60 s; reanalysis extraction from 1125 s to about 320 s.
- **Docs:** `docs/v0-scope.md` line 205 (ICON extraction paragraph) and the 5-15 s extraction target at line 383, `docs/touchpoint-maps.md` (weather extraction rows; the citation of `exact_extract_grid_extractor.py:98` at line 166 will shift), `docs/standards/orchestration.md` timing figures; no spec type changes.

## Gate

Unit and equivalence tests above; ruff, pyright ratchet; the full unit suite (extractor is imported by the forecast cycle and the reanalysis adapters); one independent review of the PR; owner merges; deploy to the mini only after the merge; T3 numbers recorded before the shadow schedule (Plan 805) is switched on.

```json
{
  "tasks": ["T1", "T2", "T3"],
  "dependencies": {"T1": [], "T2": [], "T3": ["T1", "T2"]},
  "phases": [
    { "id": "phase-1", "tasks": ["T1", "T2"], "parallel": true },
    { "id": "phase-2", "tasks": ["T3"], "depends_on": ["phase-1"] }
  ]
}
```
