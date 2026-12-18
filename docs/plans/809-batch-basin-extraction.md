---
status: DRAFT   # written 2026-12-18 from a measured read-only investigation; not yet reviewed; only the orchestrator sets READY after an independent review
created: 2026-12-18
plan: 809
title: Batch basin extraction — materialise the ICON grid once, stack the reanalysis days into one call
scope: Make the two slow basin-average extractions fast without changing what they compute. ICON forecasts (MeshBasinExtractor) read every station average from a lazy, never-loaded grid; the MeteoSwiss reanalysis (ExactExtractGridExtractor) makes one call per day. Same averaging, same output schema, same fallbacks.
depends_on: []
blocks: []
related: [087, 090, 805, 140]
open_decisions: [D2]
source: Owner 2026-12-17/18: "why is this so slow", "can we batch-extract, one layer with all outlines". Measured on the mini 2026-12-18 (read-only investigation; image dev-bb9ad1d1, cycle 20261218T00).
---

# Batch basin extraction (Plan 809)

## Why

The 06 UTC daily forecast cycle of 2026-12-18 took 2245 s of a 2400 s limit. NWP step 2084 s: STAC walk and download 334 s, zarr archive 10 s, **extraction 1528 s** (183 stations), records and database store 212 s. The shadow run (40 stations) spent 327 s on extraction. The daily weather-history flow (06 UTC) spent 1125 s of about 19.5 min in extraction. Forecasting itself is fast (about 0.6 s per gauge).

## Facts (measured 2026-12-18 on the mini unless marked)

- **ICON cause is not the vectorisation, it is that the grid is never materialised.** `adapters/meteoswiss_nwp.py:1095-1104` opens the GRIB files with `chunks={}`, so the dataset stays dask-backed; `run_forecast_cycle.py:1850` passes that lazy `result_object.values` to the extractor. `MeshBasinExtractor.extract` then calls `da.isel(values=cell_idx).mean(...).values` once per station and parameter (366 times per cycle), and each call decodes the whole forecast again (0.83 s per station-parameter at 24 steps, about 4.1 s at 121 steps; production 4.17 s = 1528 s / 366). The same code on an in-memory grid takes 0.007 s per station-parameter (about 10 s for all stations, extrapolated).
- **Cell assignment is already one spatial join** (`_assign_cells`), 0.22 s for 187 stations (183 by join, 4 by the nearest-cell fallback; cells per basin min 1, median 62, max 8780). The mesh coordinates are identical across four compared cycles. A cache would save about 0.2 s: not built.
- **Method, unchanged by this plan:** ICON mesh cell centres inside the basin outline (point-in-polygon), unweighted mean with NaN skipped, nearest-cell fallback within 0.04 degrees, out-of-extent raises `ExtractionError`, an all-NaN member is dropped. No area weighting on the mesh (no cell outlines). Reanalysis keeps exactextract's area-weighted `mean`.
- **Prototype (scratch, not in the repo):** a scipy CSR indicator matrix (stations x cells) applied per time slab with NaN handled as numerator/denominator, rows built with polars. 187 stations, 2 parameters, 121 steps from the zarr: 2.06 s, peak process RSS 1.47 GB including about 0.34 GB baseline. On the lazy GRIB grid at 24 steps: 2.05 s. Equivalence on real data (14 stations incl. 4 nearest-cell and 8 single-cell stations, 121 x 21 x 2): max abs difference 3.2e-6, same NaN pattern. The existing code accumulates in float32, so it differs from a float64 reference by up to 2e-4 (largest basin, a temperature near 2-3 degC); the prototype matches float64 exactly. Not bit-identical to today's output.
- **Reanalysis (MeteoSwiss open data):** already one call over all 186 polygons, but one call per 2D slice, about 2.8 s each (90 calls = 1125 s: 10 monthly files at about 85 s and 80 single days at about 2.9 s). On a synthetic 275x359 grid with the real basins: per slice 2.68 s (matches production, so the cost is polygon coverage), 31 time bands in one call 7.9 s (0.26 s per slice), max difference exactly 0.0; coverage weights computed once (2.8 s) then applied as a sparse matrix to 31 slices 0.01 s, difference 0.0. **Unmeasured:** no real MeteoSwiss file was fetched, so the real grid and its reprojection are unverified.
- **ERA5-Land:** same extractor, called only from `scripts/backfill_era5_land_history.py` and the Nepal stack (manual): gets the fix for free through the shared class, no separate work. **Nepal IFS:** the gateway averages server-side, no extractor runs in SAP3. **Elevation bands:** stub, nothing to do.
- **Records and store (about 212 s for 930k rows):** about 208 s is the insert into `weather_forecasts` (112 GB, 4 btree indexes incl. a unique expression index), record building only 3.1 s (`store/weather_forecast_store.py:27`, one executemany with ON CONFLICT DO NOTHING). COPY would remove driver overhead but not index cost: unmeasured 2-4x. Out of scope here; T4 only measures.
- **Memory:** mini Docker VM 33.3 GB; the worker is limited to 24 GB and uses 3.1 GB.

## Decisions

- **D1 (decided, not open): no change of method.** Same cells, same unweighted mean, same fallback and failure contract. Anything that changes a forecast value beyond float noise is a defect.
- **D2 (owner, recommended yes):** accept float-noise differences. The new code accumulates in float64, so values differ from today's float32 accumulation by up to about 2e-4 (temperature degC, precipitation mm); nothing is bit-identical. Stored past forecasts are not recomputed.
- **D3 (decided):** slab by valid_time (a few steps at a time), not "load everything": a full float32 load of two parameters is about 6 GB, the slabbed prototype peaks at about 1.5 GB.

## Tasks

- **T1 ICON batch extraction.** In `preprocessing/mesh_basin_extractor.py`: build the indicator matrix once per call from `_assign_cells`; for each parameter and valid_time slab, load the slab once (materialise), compute numerator and denominator products, produce means with NaN where the denominator is 0; build rows with polars. Keep the existing public `extract` signature, the `extraction.started/completed` log events with their fields, `skipped` handling, out-of-extent and dropped-member passes. Tests: equivalence against the old implementation kept in the test module as a reference oracle (small synthetic mesh + at least one real-shaped fixture), tolerance 1e-4 absolute; cases: partial NaN cells, all-NaN member dropped, NaN-only-precipitation member, NaN at one step on a fallback station, single-cell basin, empty assignment -> ExtractionError, member and non-member grids, station with no basin skipped; a bounded-memory test (slab size parameter honoured). Mutation-check the NaN denominator and the slab boundary.
- **T2 Reanalysis time bands.** In `preprocessing/exact_extract_grid_extractor.py`: pass several valid_times in one `exact_extract` call as bands (xarray 3D input) instead of one call per slice, keeping `ops=["mean"]` and the output row schema; verify on a fixture that results equal the per-slice path exactly. Gate (T0 inside T2): fetch one real MeteoSwiss monthly file on the mini (open data, read-only), run old and new paths on 3 days and 10 stations, require max difference below 1e-9 and record the timing. Cached coverage weights are NOT part of this plan unless the T0 timing shows the band version still above 5 minutes for the daily flow; then add a follow-up decision.
- **T3 Measure on the mini after deploy** (staging only): one manual daily cycle and one shadow run, record `extraction.completed` duration, total cycle duration, peak worker memory; one `ingest-weather-history` run, record flow duration. Compare against the 2026-12-18 numbers above; write the result into this plan. Expected (extrapolated, not promised): ICON extraction from 1528 s to under 60 s; reanalysis extraction from 1125 s to under 200 s.
- **T4 Store measurement only.** Time the 930k-row insert with the current path and with COPY on a throwaway copy of the table structure (no production table writes); decide in a follow-up only if the gain is above 2x.
- **Docs:** `docs/v0-scope.md` (ICON extraction paragraph), `docs/touchpoint-maps.md` (weather extraction rows), `docs/standards/orchestration.md` timing figures; no spec type changes.

## Gate

Unit and equivalence tests above; ruff, pyright ratchet; the full unit suite (extractor is imported by the forecast cycle and the reanalysis adapters); one independent review of the PR; owner merges; deploy to the mini only after the merge; T3 numbers recorded before the shadow schedule (Plan 805) is switched on.

```json
{
  "tasks": ["T1", "T2", "T3", "T4"],
  "dependencies": {"T1": [], "T2": [], "T3": ["T1", "T2"], "T4": []},
  "phases": [
    { "id": "phase-1", "tasks": ["T1", "T2", "T4"], "parallel": true },
    { "id": "phase-2", "tasks": ["T3"], "depends_on": ["phase-1"] }
  ]
}
```
