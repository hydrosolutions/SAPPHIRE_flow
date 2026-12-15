---
status: READY   # set by the orchestrator 2026-12-10 after two independent reviews (owner condition met); only M0, M2a, M2c may start; later milestones need their own numbered plans
created: 2026-12-10
plan: 800
title: Sub-daily Swiss discharge models that match or beat the BAFU forecast
scope: Build one scoreboard that compares our live models, Sandro's global pre-trained models, the BAFU operational forecast and Google's forecasts on Swiss gauges. Then bring the best sub-daily candidate (zero-shot, fine-tuned, or trained from scratch) to staging as a shadow model. Not Nepal. Not production.
depends_on: []
open_decisions:
  - D7 route for a multi-resolution model: SAP3 delivery (Plan 805), an FI change, or a single-branch model (M0 item 2 recommends; owner confirms)
  - D5 training from scratch needs compute the mini may not have (see M4); owner to choose if the M0 timing says so
  - D6 the sub-daily metric set beyond flood detection, once M3 shows where the models differ
  - D8 ForecastInterface change: none found by M0; reopen only if Plan 805 finds a gap
---

# BAFU sub-daily model evaluation — vision and milestones

**READY (2026-12-10).** Set by the orchestrator after two independent reviews of the final text, the
owner's condition (2026-12-10). Only M0, M2a and M2c may start now; every later milestone needs its own
numbered plan (below) and review before implementation.

**Plan numbers (granted by the owner, 800+):** 800 this umbrella · 801 ICON archive gaps (M2c) ·
802 BAFU API history and adapter (M2a) · 803 hourly forcing backfill (M2b) · 804 scoreboard (M1) ·
805 sub-daily onboarding (M5a) · 806 fine-tuning (M4) · 807 shadow model (M5). Each is written when its
milestone starts; M0 and M3 are work inside 800.

## Vision

By the end of this work we know, with numbers, whether a deep-learning sub-daily model
(Sandro's `aquacast` family, forced by MeteoSwiss data) can forecast Swiss river discharge
as well as or better than the BAFU operational forecast, and we have the winner running as
a shadow model on the staging mini. "Known" means a repeatable scoreboard, not a one-off notebook.

**Reference to beat:** the BAFU forecast shown on the dashboard (quantiles min/p25/median/p75/max,
54 gauges: 41 river, 13 lake; collected hourly on the mini since 2026-07-10).
**Also scored:** Google GRRR reforecasts (public archive), live SAPPHIRE models, the global
pre-trained models.

## Measured starting point (2026-12-10, mini read-only)

- Live: `cmal_small` on one 173-station group; regression models on 149 stations; persistence and
  climatology fallbacks. **Everything live is daily.** `cmal_pool_pt` registered, not assigned.
- `cmal_small` hindcast (reanalysis forcing, 2016–2020, 172 stations): median NSE ≈ 0.55.
  ⚠ Flat across lead times and persistence day-1 NSE 0.38 look wrong; **unverified, M0 checks them.**
- Measured discharge on the mini is ~10-minute, 172 stations (since at least 2026-10-11).
- **ICON archive already exists (measured on the mini, 2026-12-10):** `weather_forecasts` holds
  `icon_ch2_eps` precipitation and temperature as basin averages per station, 21 members, 121 hourly
  valid times per cycle (120 h), since 2026-07-03. Radiation is not collected. M2c shrinks to retention,
  radiation (optional) and monitoring.
- **Mini storage is tight: 262 GiB free on a 3.6 TiB volume (93% used).** Any new archive needs a size
  estimate and retention rule first. Hardware: **Apple M4 Pro, 64 GB RAM, arm64.** PyTorch can use the
  Apple GPU (MPS) when run natively, **not** inside the Docker image (CPU-only torch). Whether aquacast
  runs on MPS is unverified (M0 item 7).
- **BAFU API works (probed 2026-12-10, no key):** hourly discharge for station 2009 returned for 2015;
  the station's coverage starts in 1863. The hourly depth per station is still to be measured.
- MeteoSwiss reanalysis we hold is **daily** (RhiresD, TabsD, …). No hourly gridded history.
- ICON-CH1/CH2-EPS are served for **24 h only**: no past archive exists anywhere. Only our own
  collection preserves forecasts.
- Sub-daily candidate: `cmal_global_subdaily_PT` (multi-timescale LSTM, 168 h lookback,
  72 h horizon, 3 h steps, issue 00/06/12/18, P and T2m only). Trained on 2.1k basins,
  **no Swiss basin in the 3-hourly branch (its daily encoder `cmal_pool_PT` saw CAMELS-CH to 2013)**; CAMELS-H test NSE median 0.95 at step 1, 0.74 at step 5.
- Swiss gauges (129–165) are inside every global model's training set ⇒ **leakage risk**.
- Google GRRR reforecasts are public Zarr on Google Cloud Storage, no key needed (the Nepal
  fetch used `streamflow/c/<chunk>`, gauge ids `subhybas_*`, issue-date and lead-time coordinates).
  It is a *reforecast*, not an archive of what Google issued operationally.

## Decisions already taken (owner, 2026-12-10)

- **D1 (closed):** the mac mini trains and fine-tunes. If it cannot (no GPU), we look for another
  solution; that is D5, decided only after M0 measures how slow it is.
- **D2 (closed for now):** judge on **flood detection** first (POD/FAR/CSI at BAFU danger thresholds,
  peak timing). Other metrics are reported, not decisive.
- **D3 (closed):** rivers only. No lake-level gauges in this work (41 of the 54 BAFU forecast gauges).
- **D4 (closed):** a "better than BAFU" result may leave the team.
- **Reuse first; robust MVP where we must build.** No new framework; extend what exists.
- **Operational tasks are Prefect flows; history is one-off operator scripts.**
- **Results reach people through the existing API and the forecast-review dashboard**, which reads
  the mini over the API. We do not build a second dashboard.
- **The mini's storage is usable** for archives, artifacts and scoring outputs (it has no backup
  drive: anything irreplaceable must be copied off by us).

- MeteoSwiss forcing only; forecast ICON first, reanalysis where no forecast exists.
- Train from scratch is allowed if fine-tuning is not enough.
- Sub-daily is the main goal; daily is secondary and follows. Go step by step.
- Target: as close as possible to BAFU, ideally better.
- Compare all sources we can evaluate.
- Continuous Prefect flows only for forward-only sources; history is backfilled by operator scripts.

## Review findings folded in (independent review 2026-12-10; blockers verified in code)

- 🔴 **The sub-daily checkpoint cannot be onboarded today.** `adapters/forecast_interface.py`
  (`_assert_single_deliverable_dynamic_branch`) raises `UnsupportedModelRequirementError` for any
  requirement with more than one `time_step` branch, "until multi-resolution delivery (Plan 153)".
  `cmal_global_subdaily_PT` has a daily and an hourly branch. M3 (offline) is unaffected.
  **Where the gap is (checked in ForecastInterface 2026-12-10):** the FI itself already expresses several
  resolutions: `InputRequirement.dynamic` and `StationInputs.dynamic` are both dicts keyed by time step.
  The limit is on the SAP3 delivery side (ours). Under AGENTS.md that is path 1: fix SAP3, not an FI issue.
  An FI issue is justified only for something the FI truly cannot say; candidates to check in M0 item 2:
  `ModelInputs.grid` is one `GridDeclaration` (one step) for a two-branch model; no way to declare
  allowed issue hours (00/06/12/18); a per-branch forecast horizon. **The owner wants an FI issue draft
  prepared if M0 confirms a real gap (D8); Sandro may already hold the model-side view.** Fallback if SAP3
  delivery proves too large: a single-branch hourly model from Sandro.
- 🔴 **The aquacast shim refuses non-daily steps** (`models/aquacast/_shim.py`: mm/day relabelled over a
  non-daily step is wrong, Plan 181 D1). Sub-daily unit translation must be built and tested with a real
  checkpoint. That is M5a.
- 🔴 **Forecast-lab is daily-aligned** (`services/forecast_lab/snapshot.py` day-start truncation, 22-hour
  completeness rule). The reuse covers the BAFU archive reader and the snapshot contract idea, not the
  alignment. The sub-daily scoreboard and its dashboard view are new work.
- 🔴 **The evaluation window may hold too few floods.** About 5 months, mostly summer. Flood detection is
  decisive only with enough events; M1 sets a minimum event count.
- ⚠ Global checkpoints were trained on Swiss basins: a zero-shot result is clean only after the
  checkpoint's training end date. Scores with reanalysis forcing are "perfect-forcing" and never enter the
  BAFU comparison.

## M0 results (2026-12-10; measured, not assumed)

| # | Finding | Effect on the plan |
|---|---|---|
| 2 | The sub-daily checkpoint declares a **daily branch** (lookback 210 d, forced inputs 4 d ahead) and a **3-hourly branch** (lookback 56 steps = 168 h, forced 24 steps = 72 h ahead), P and T2m, 50 statics, one discharge target (quantiles, mm per *3-hour step*). The FI already expresses this (`InputRequirement.dynamic` is keyed by time step); aquacast already ships and documents the sub-daily FI path. **No FI gap found** (issue hours are our deployment decision, owner-confirmed earlier). | D7 → SAP3 delivery (Plan 805). D8 → no FI issue; reopen only if Plan 805 finds one. |
| 1 | `weather_forecasts` rows are never pruned (permanent archive), ~0.64 GB/day incl. indexes ⇒ ~400 days of room; raw grids pruned after 3 days. Volume 93% used, 267 GiB free; Docker images 154 GB (109 GB reclaimable). | Plan 801 = staleness alert only. A Docker prune frees space; retention not urgent. |
| 6 | The odd skill numbers are **explained, not bugs**: persistence repeats the previous day's mean (day-1 NSE 0.38, ~0 by day 5); `cmal_small` is flat because the hindcast uses reanalysis at every lead. Its ~0.55 NSE is optimistic and is **not** comparable with BAFU. | Never quote live hindcast skill against BAFU. |
| 9 | 165 stations have BAFU thresholds; **40** river gauges (not 41) have BAFU forecasts and all 40 have thresholds. Since 2026-07-03: **1 Moderate event at 1 gauge, 0 above** (dry half-year). | Flood detection at official levels cannot be scored on the live window. See D2 revision below. |
| 10 | Daily global models: train ends 2016 (`cmal_global`, `cmal_small`) or 2011/2012-2018 (`cmal_pool_PT`, `cmal_2`); tests end 2018/2020. Sub-daily: train 2010–2019, test 2020–2024, no Swiss basins. | **Any Swiss window from 2021 on is clean for every global model.** The 2026 BAFU overlap is clean. 2016–2020 hindcasts are not. |
| 3 | BAFU API hourly and 10-min Q start **1974-01-01** for most forecast gauges (not 1863); full years complete (8,760 h). Newest values lag 1–2 h. 420 stations have Q. **Bulk files are far easier**: monthly `.csv.gz`, no credentials, `https://data.bafu.admin.ch/download/water/observations/live/data/<yyyy>/water_observations_<yyyy>_data_1hour_mean_<yyyymm>.csv.gz`; hourly record ≈ 1.4 GB total, 10-min ≈ 6.8 GB. Timestamps are UTC, **interval start**. | M2a is a bulk-file backfill script, not an API crawl. The observation adapter keeps LINDAS for the live feed (instantaneous points); API/bulk values are interval-start means: record the difference. |
| 5, 11 | Google GRRR reforecast: `gs://flood-forecasting/hydrologic_predictions/distributed_model_2026_11/reforecast/streamflow.zarr`, **issue dates 2016-01-01 to 2025-12-31, daily, lead 0–10 days daily**; 591 outlets in the Swiss box; nearest outlet within 1 km for 8 of 41 gauges, within 3 km for 18, 4–9 km for the rest. Matching is **low-to-medium confidence** (needs drainage-area check). Recalibrated 2026-11-30. | Google GRRR **ends 2025-12-31; the BAFU archive starts 2026-07-10: they never overlap.** Google vs BAFU is only possible through the operational API (waitlist) going forward. Google vs observations vs our models is possible over 2016–2025 (daily only). |
| 4 | **No open hourly gridded archive** of Swiss precipitation or temperature. CombiPrecip hourly: rolling 14 days online; archive "on request via contact form" (2005 on a search snippet, unconfirmed). Gridded analyses are daily only. SwissMetNet stations: open archive, hourly and 10-min, 1980s on, points only. ERA5-Land: owner excluded. | Owner rule: open data only, no request (D9 withdrawn). M2b = SwissMetNet interpolation. |
| 7, 8 | Epoch timing and the non-daily audit of reused code are **not done**. SAP3 operational input assembly has several daily-only paths (`time_step != timedelta(days=1)`). | Epoch timing moves to the M3/M4 boundary (needs hourly data). The audit becomes the first task of Plan 805. |

## What we reuse (verify each in M0; do not rebuild)

| Need | Existing code |
|---|---|
| BAFU forecast archive and reader | `adapters/bafu_forecast.py`, `flows/collect_bafu_forecasts.py`, `services/forecast_lab/bafu_archive.py` |
| BAFU vs SAPPHIRE side by side, served to the dashboard | `services/forecast_lab/` (`bafu_archive.py`, `db_sources.py`, snapshot contract), `cli/export_forecast_lab.py`, `api/forecast_lab_schemas.py`. **Daily only today**; the sub-daily alignment is new |
| BAFU observation collector and QC | `adapters/bafu_observation.py`, `flows/collect_bafu_observations.py`, existing QC rules |
| Skill metrics, danger-threshold contingency, peak timing | `services/skill/service.py` (POD/FAR/CSI per danger level, from probabilities), `forecast_peaks.py`, `adapters/bafu_thresholds.py`, `skill_scores` (has `lead_time_hours`). Hourly-lead and peak-timing-in-hours support unproven |
| Hindcast runs | `flows/run_hindcast.py`, `services/hindcast*.py` |
| Fine-tuning a model artifact, evidence, promotion | Plan 399/405: `services/fine_tuning.py`, `fine_tuning_evidence.py`, `fine_tuning_review.py`, `model_artifact_warm_start`; `scripts/create_station_group.py` |
| Onboarding a model artifact | `flows/onboard_model.py`, `flows/import_model_artifact.py`, `models/aquacast/` shim, deployment-owned config (Plan 2026-12-06) |
| NWP fetch and station aggregation | `adapters/meteoswiss_nwp.py`, `weather_forecasts` table, `flows/run_forecast_cycle.py` |
| Past forcing backfill | `scripts/backfill_meteoswiss_history.py`, `adapters/meteoswiss_open_data_reanalysis.py`, `historical_forcing` table |

Build new only where this table has a hole: the sub-daily time grid in the forecast cycle (if missing),
the BAFU API client, the Google GRRR reader, and the scoreboard's cross-source join.

## Operational surface (what runs unattended, and where results show up)

**Prefect flows (operational, scheduled, with heartbeat and staleness alert like the BAFU collectors):**
- ICON hourly archive: **already collected by the forecast cycle**; only retention and a staleness alert
  are added (Plan 801). The adapter's allowlist is precipitation and 2 m temperature only, so radiation needs a PARAM_GROUPS row.
- BAFU observation collector (existing; later reads the BAFU API).
- The sub-daily forecast cycle for the shadow model, at 00/06/12/18 UTC.
- Skill/scoreboard recompute, weekly.

**One-off operator scripts (run by hand, logged, idempotent):** BAFU hourly history backfill,
hourly MeteoSwiss forcing backfill, Google GRRR extract, fine-tuning runs, offline zero-shot runs.

**Dashboard path:** the shadow model's forecasts are stored by the normal forecast cycle, appear
through the existing `/api/v1` forecast and forecast-lab endpoints, and the dashboard reads them from
the mini. The scoreboard's summary (per-source skill, flood detection) is exported through the same
forecast-lab snapshot contract, not a new endpoint, unless M0 shows the contract cannot carry it.

**Mini storage:** archives (ICON, BAFU forecasts, Google extracts), training data, artifacts and
scoreboard outputs live under named volumes the stack already mounts. M0 measures free space and the
growth rate of the ICON archive; a retention rule is part of M2c.

## Principles

1. **Scoreboard before models.** No model is called "better" until M1 exists.
2. **Time-based holdout.** Swiss basins are in the training sets; split by time, never only by basin.
3. **Same gauges, same issue times, same leads** for every source, with the same observations.
4. **FI contract:** any model that enters SAP3 conforms to ForecastInterface; anticipated failure is
   *returned* as `ModelFailure`. Gaps get an FI issue, not a SAP3 workaround.
5. **Time conventions:** sub-daily = UTC, daily = local per basin (modeller-confirmed).
6. **Evaluation-only data stays quarantined** (BAFU forecasts, Google): never a training input.
7. **MVP:** no hardening beyond what protects a gate.

## Milestones

```json
{
  "M0": [],
  "M1": ["M0", "M2a-levels"],
  "M2a": ["M0"],
  "M2b": ["M0"],
  "M2c": ["M0"],
  "M3": ["M1", "M2a-levels"],
  "M4": ["M3"],
  "M5a": ["M0"],
  "M5": ["M4", "M5a"],
  "M6": ["M5"],
  "M7": ["M6"]
}
```

M2a, M2b, M2c and M5a run in parallel with M1. M2c is no longer time-critical (the archive exists) but
the disk is tight (262 GiB free), so its retention rule comes first.

### M0 — Measure before building (read-only, ~2 days)

M0 item 2 goes first (the epoch timing in item 7 needs the checkpoint to load). Item 1 and the retention
rule for the ICON archive (M2c) do not wait for the rest.

Answer these with evidence, each as a short note in the plan:
1. ~~What `weather_forecasts` holds~~ **Measured:** hourly, 21 members, precipitation and temperature.
   Still to measure: retention rule, growth per day, the raw grid store and the known prune bug.
2. Load `cmal_global_subdaily_PT` locally and read its real `InputRequirement`. Expected: the FI adapter
   guard and the shim's daily-only units reject it (see review findings). Decide with evidence: (a) SAP3
   multi-resolution delivery (Plan 805), (b) an FI issue for any gap the FI cannot express (draft saved
   under `docs/fi-issues/`, filed only with the owner's go-ahead), (c) the single-branch fallback.
   Ask Sandro what he has already raised on the model side.
3. BAFU API: history depth per station at 10-min and hourly; compare with the LINDAS archive; bulk
   `.csv.gz` size.
4. Hourly MeteoSwiss gridded products for the past (precipitation, T2m): what exists, resolution, licence.
5. Google GRRR Zarr: which Swiss gauges are in `gauge_id`, issue-date range, lead times, time step.
6. Re-check the suspicious live skill numbers (flat `cmal_small`, persistence day-1 NSE 0.38).
7. Mini compute: wall-clock of one fine-tuning epoch of `cmal_global_subdaily_PT` on ~30 gauges, on CPU
   and, if aquacast supports it, on MPS run natively outside Docker. This decides D5. (Hardware and free
   disk are already measured, see above.)
8. Which of the reuse-table components already handle a non-daily time grid, and which do not.
9. BAFU danger thresholds present for how many of the 41 river forecast gauges; flood events (above
   danger level 2 and 3) observed in the overlap window since 2026-07-10.
10. Training end date of every global checkpoint (for leakage). Retention and growth of the NWP tables and
    grids on the mini (a grid prune bug is known).
11. Gauge mapping between Google `subhybas_*` ids and BAFU stations; units.

**Exit gate:** each item has a measured answer; the plan's later milestones are corrected where an answer
changes them.

### M1 — The scoreboard

A repeatable scoring script (operator script, not a flow) that, for a gauge set, issue times and leads,
reads: observations, BAFU forecast parquet archive, SAPPHIRE live forecasts, and offline
model outputs, and writes one tidy table.

Decisive metrics (D2, D2r): flood detection: POD/FAR/CSI for per-gauge high-flow events and peak timing and
size error (details in Plan 804; official danger levels only where events occur). Reported alongside: pinball at q25/q50/q75 (the only quantiles BAFU publishes), MAE, NSE, skill vs
persistence. No ensemble CRPS for BAFU. Rivers only (D3). Built on the existing skill and forecast-lab
code where it fits (see reuse table); the hourly alignment and event scoring are new code (Plan 804).

A sub-daily alignment (issue hour and lead hour) over the BAFU archive is new code; the daily alignment
in forecast-lab is not reused. Observations used as truth are the same series for every source.
**Event definition (D2r, decided by owner 2026-12-11):** the live window has no floods, so the
comparison uses per-gauge **high-flow events** (discharge above the gauge's 95th percentile of its own
record), scored by hit rate, false alarms, peak timing and peak size, with official BAFU danger-level
scores added whenever such events occur (M6 spans spring and summer 2027).
**Exit gate:** reproduces a BAFU-vs-persistence-vs-`cmal_small` table on the overlap window since
2026-07-10 for the gauges they share, with sample sizes shown, reviewed by one independent reader.
**Minimum event count (set from M0 item 9):** if the window holds too few events for POD/FAR/CSI, the
BAFU comparison is reported as descriptive, or lower thresholds are used and labelled as such.

### M2a — Hourly discharge history

One-off backfill script (Plan 802) from the **bulk monthly files** (hourly: ≈ 1.4 GB for all stations
1970–2026; 10-min ≈ 6.8 GB, only if needed) into a parquet archive on the mini (or the store if a DB
write needs onboarding). Hourly Q starts 1974 at most forecast gauges. The live observation feed stays
on LINDAS; note that bulk and API values are interval-start means while LINDAS gives instantaneous
points, and store which is which.
**Exit gate:** ≥ 5 years hourly Q (or full coverage if shorter) for the BAFU forecast gauges, QC'd by the existing rules, counts reported.

### M2b — Hourly forcing for the past

Basin-mean hourly P and T2m for the training and fine-tuning period (Plan 803). M0 found no open hourly gridded
archive. Owner rule (2026-12-11, D9 withdrawn): only openly published MeteoSwiss data is used, no data requests.
So: SwissMetNet hourly stations (precipitation and temperature) interpolated to the basins, with precipitation
rescaled to the stored RhiresD daily basin totals (plain interpolation kept beside it). Biased in high catchments
(stated caveat). A new reader (CSV for SwissMetNet) is needed. **Default period from 2018:** before 2018 the
hourly stamps use a legacy SYNOP-based window (16:00 covers 15:50 to 16:40), so those hours are never pooled with
later ones. The ICON archive only grows from 2026-07 and serves as an overlap check.
**Exit gate (Plan 803):** forcing aligned to the model's 3-hourly UTC grid; binding checks are the daily-grid
comparison (RhiresD/TabsD), the leave-one-out station check and the ICON check, the last using the stitched
ICON leads 1 to 12 h on the 2026 overlap (lead-0 precipitation is zero by construction) and covering only that period.

### M2c — Forward collectors (Plan 801)

The ICON-CH2-EPS archive already runs inside the forecast cycle (hourly, 21 members, P and T2m).
What is left:
- A retention rule and a size estimate, because the mini has 262 GiB free.
- Radiation (shortwave, longwave) only if a candidate model needs it: a `PARAM_GROUPS` row.
- A staleness alert on the archive if none exists.
- CH1-EPS (33 h, 1 km, 3-hourly) only if M3 shows the short horizon matters.
- Google forward collector only if the operational API gives access later. GRRR cannot be compared with
  BAFU forecasts (no overlap), so the operational API is the only route to Google-vs-BAFU.
**Exit gate:** archive growth per day measured, retention rule in place, a missing cycle raises an alert.

### M3 — Offline first answer (no SAP3 integration)

Run, outside SAP3, on the M1 scoreboard: `cmal_global_subdaily_PT` zero-shot on a first set of ~20–30
Swiss gauges; `daily/cmal_global`, `cmal_pool_PT`, `cmal_2` as daily comparators; live `cmal_small`.
Window and forcing (owner 2026-12-11, M3 first): the window is the overlap of the ICON archive and the
BAFU forecast archive (since 2026-07-10), forced with archived ICON hourly P and T2m. No hourly weather history (M2b) is needed for M3; the only history it needs is
the per-gauge event levels from the Plan 802 discharge history (called M2a-levels in the dependency list). M2b becomes conditional: built only if M3 shows fine-tuning is worth it.
Clean-comparison rule: score only issue times after each checkpoint's training end date; scores using
reanalysis forcing are labelled perfect-forcing and excluded from the BAFU comparison.
**Exit gate (decision):** a table, and the owner decides: zero-shot good enough to onboard, fine-tune,
or train from scratch. The numeric bar (for example flood POD at least BAFU's at equal FAR) is written
down before the first run.

#### M3 protocol (DRAFT 2026-12-11, written before any model run; independent review round 1 applied)

Feasibility measured by a read-only check on 2026-12-11. The checkpoint (`config.yaml`, `checkpoints/best.pt`) is a
Dropbox training folder, not in any image; it loads through aquacast's own adapter outside SAP3 (the shim is not
involved). It has a 3-hourly branch (168 h past, 72 h ahead) and a daily branch (210 days past, 4 days ahead); **both
take past discharge as an input**, so M3 is not an ungauged test: the model sees observed flow, as BAFU does.

**What M3 can and cannot show.** The result is "zero-shot on seen basins, later period". The 3-hourly branch was
trained on CAMELS-H and LamaH basins (no Swiss gauge in its basin lists, to be grepped by T0), but its daily encoder
(`cmal_pool_PT`) was trained on Caravan including CAMELS-CH Swiss basins to 2013. "Clean" below means clean in time only.
T0 lists which of the 40 gauges are CAMELS-CH (by id) and the table is split into in-CAMELS-CH and not-in. The table
supports no claim about performance at a gauge the model has never seen (relevant for Nepal).

**Run design (decided, owner may overrule):**
- Gauges: the 40 BAFU-forecast gauges (all have the 50 statics, hourly truth and forcing); inference cost is small.
- Issues: 00/06/12/18 UTC from the first issue whose 168 h lookback is covered (about 2026-07-18 12Z) to 2026-11-30.
  Issues whose lookback touches the archive hole (about 08-03 to 08-12) or any uncovered hour are dropped, never
  filled. The dropped count per gauge is printed, persistence and BAFU are scored on the same reduced set, and the
  final issue count is written into this plan before the full run.
- Forcing: the past leg is built from the freshest earlier ICON cycle at each hour (control member), the future leg
  from the issuing cycle, all 21 members. Every member shares one past, so the spread covers future forcing only.
  The pooled forecast is an equal-weight mixture of the per-member quantiles on a dense grid (a copy of the yaml; the
  Dropbox files are never written to or committed). q_min/q_max are the pooled 5 % / 95 % quantiles, labelled so, and
  never compared with BAFU min/max. A control-only run is kept as a second row.
- Train/serve gap (printed beside every table; a bad result cannot be pinned on the model without it): the model was
  trained on observed/reanalysis forcing and is served a stitched forecast past. Diagnostics: (a) per gauge, the lead-0
  mismatch between the stitched past and the following cycle's lead-0 values; (b) a second run whose past leg is the
  issuing cycle's own control member. Daily branch: past leg is MeteoSwiss daily reanalysis plus BAFU discharge, the 4
  future days ICON, a mix of two sources the model never saw together; an all-ICON variant is run if the daily past can be
  built from ICON, otherwise reported as not run. Daily boundary follows the modeller's rule (daily = CET day).
- Units and stamps: 3 h precipitation is the sum of three hourly de-accumulated values (T0 checks once that ICON
  precipitation is de-accumulated exactly once), T2m the mean. Aquacast stamps are interval starts, so the extractor adds
  3 h to meet Plan 804's end-stamp convention and applies Plan 804's own convention for BAFU stamps, not a new one; the
  hand check includes a stamp check. mm per step is converted with one catchment area per gauge: BAFU's catchment area,
  with the ratio to the area in the 50 statics printed per gauge (a gap above 5 % is reported). The 3 h truth is the mean of
  the hourly values, as in Plan 804; T0 states whether this matches the model's training target aggregation.
- Comparators on the same sample: BAFU, persistence, live `cmal_small`; daily `cmal_global`, `cmal_pool_PT`, `cmal_2` only if
  their checkpoints are as easy to load, else "not run".
- Sample and pairing: Plan 804's same-sample rule (gauge, issue and valid time that BAFU, persistence and the model all
  have, within the common horizon); BAFU paired to the newest run at or before the issue and at most 6 h old, so its lead is
  longer by its age (median age printed; this slightly favours the model at short leads).

**Numeric bar (frozen before the first run; any later change is logged with its reason).** Frozen at the commit that
contains this section. All on the 3 h grid, q50, versus BAFU, per gauge then summarised:
- Accuracy ratio R per gauge = model MAE / BAFU MAE over lead 0 to 24 h. **A**: median R ≤ 1.25 and at least 60 % of
  gauges have R ≤ 1.5, and skill ≥ 0 (below). **B**: not A, median R ≤ 1.5. **C**: median R > 1.5 or skill < 0.
  The 1.25 and 1.5 are owner-judgement values fixed before data: BAFU is calibrated per gauge on years of data, and a
  25 % shortfall is about the most a fine-tune can plausibly close. Also printed (not in the rule): pooled R, MAE
  normalised by gauge mean flow, and the buckets 0 to 6 h, 6 to 24 h, 1 to 3 d as in Plan 804.
- Skill = 1 − MAE_model / MAE_persistence per gauge, median over gauges, leads 6 to 24 h (persistence is the last truth at
  least 2 h before the issue, held flat; at 0 to 6 h it is too hard to beat in a dry window and is printed only). Required:
  model skill ≥ 0 and not more than 0.05 below BAFU's skill at 6 to 24 h.
- Floods: Plan 804's independent-event count on the same 3 h grid and sample; decidable only with at least 10. Then POD at
  q50 at least BAFU's with FAR no more than BAFU's + 0.10; q75 also printed (never one alone). Hits, misses and false
  alarms are printed beside the rule; it is read on the counts, with no significance claim. Expect "not decidable" in this
  dry window (one Moderate event at one gauge since July).

| accuracy \ floods | pass | fail | not decidable |
|---|---|---|---|
| A | onboard zero-shot (owner) | fine-tune (M4) | **provisional** onboard for evaluation only; re-run the same bar on a spring/summer 2027 window before any flood use |
| B | fine-tune | fine-tune | fine-tune |
| C | owner chooses: from scratch or stop | same | same |

The table decides nothing alone; the owner does. A low-flow summer never approves a flood tool.

**Tasks:** T0 checks (basin-list grep, CAMELS-CH ids among the 40, ICON precipitation de-accumulation, training-target
aggregation, catchment-area ratio); T1 extractor and runner (`scripts/`, aquacast venv; writes the scoreboard long table,
a drop log and the train/serve diagnostics); T2 independent hand check of one issue at one gauge (inputs and stamps)
before the full run; T3 full run and scoreboard report; T4 write the result and the frozen-bar commit here and ask the owner.

#### M3 T0/T1 status (2026-12-11; the numeric bar above is unchanged)

T1 is delivered as three scripts plus a unit-tested pure module (`scripts/m3_core.py`):
`scripts/m3_extract_inputs.py` (stage 1, read-only, runs in the SAP3 worker image: DB and truth parquet to a parquet
input bundle plus drop log) and `scripts/m3_run_model.py` (stage 2, aquacast venv, pure files: runs every member, pools the
equal-weight mixture, writes the Plan 804 long table, a control-only table and the seam diagnostics). Smoke run: 2 gauges x
3 issues end to end. The full 40-gauge run (T3) has not been made.

Measured facts that differ from the draft above (decisions for the owner before T3):
- The ICON archive starts per gauge, not on 2026-07-03: 2009 and 2091 from 07-03, most gauges from about 08-28/30, 2030 and
  2205 only from 11-17. With the 168 h lookback, the issuing cycle and the archive's missing cycles the kept count is 137 issues
  for 30 gauges, 193 for two, 111 for one, 18 for two and 0 for five (4643 gauge-issues in all), not the roughly 570 per gauge
  the draft expects. Zero-kept gauges: 2024 (no daily MeteoSwiss reanalysis rows), 2029, 2034, 2085, 2181 (one to ten missing
  days of BAFU truth inside the 210-day daily lookback; the model takes `max_nan` 0, so one missing day drops the issue).
- BAFU hourly truth lacks the hour ending 00:00 on the 1st of April, May, June and July 2026 at all 40 gauges (a month-seam
  gap in the Plan 802 history). The daily past discharge accepts a 23-hour mean (flagged in `m3_extract_inputs.py`); the 3-hourly
  past is unaffected because the gap lies outside the evaluation lookback.
- Past leg: the freshest earlier cycle with lead 1 to 12 h (lead 0 precipitation is zero by construction; a missing cycle is
  covered by the next older one inside that reach, never beyond). The variant "past leg = the issuing cycle's own control member"
  cannot be built: that cycle holds no hour before its own start; the lead-0 T2m mismatch and a fresh-versus-older-cycle seam
  comparison are written instead.
- Training target and ICON precipitation checks pass (see the T0 note): the 3 h target is the 3 h mean of hourly discharge;
  precipitation is de-accumulated once. 8 of the 40 gauges are in the daily encoder's CAMELS-CH training lists; none is in the
  3-hourly model's own basin lists. BAFU area versus statics area: ratio 1.0026 to 1.0029 at all 40.

### M4 — Fine-tune (and from scratch if needed)

Fine-tune the best candidate on hourly BAFU discharge and MeteoSwiss forcing with a strict time
holdout (last N months never trained on). Train from scratch only if fine-tuning plateaus below the
target. Runs on the mini (D1). Fine-tuning goes through the existing warm-start path (Plan 399/405) where the
model fits it. From-scratch training on CPU is probably not practical: if M0 item 7 says so, the owner
decides D5 (external compute) before this milestone starts; nothing else waits on it.
**Exit gate:** holdout scores on the M1 scoreboard, leakage check recorded.

### M5a — Make a sub-daily model onboardable (new plan; on the critical path)

Per D7 (route chosen after M0 item 2): the shim's sub-daily unit translation, SAP3 multi-resolution
delivery (which would replace the fail-loud guard of archived Plan 156; "Plan 153" in the code comment
has no plan file) or the single-branch fallback, a
sub-daily forecast cycle that issues four times a day, sub-daily skill and evidence storage, and the
failure path (short 168 h lookbacks with gaps in 10-minute data return `ModelFailure`, never raise).
Starts as soon as M0 settles D7; may run in parallel with M3 and M4.
**Exit gate:** a synthetic sub-daily model passes onboarding, one issued forecast per issue hour is
stored and read back through the API.

### M5 — Onboard the winner as a shadow model

Package as an FI-compliant `aquacast` model on a sub-daily time grid (UTC), import the artifact, assign
it to a Swiss group on the mini as non-published. Sub-daily forecast cycle, skill computation and
forecast evidence already exist for daily; whatever sub-daily support is missing becomes its own plan.
**Exit gate:** a forecast row (not just a green cycle) at every issue hour for a week; a late or missing
ICON cycle is recorded as a failure, not skipped silently; model failures are returned, not raised.

### M6 — Live shadow evaluation

Score forward against BAFU (and Google where it covers) on M1 weekly.
**Exit gate:** ≥ 4 weeks of overlap, median metrics and flood-event metrics reported with confidence
intervals.

### M7 — Decision and daily follow-on

Owner decides: promote, iterate, or stop. If promoted, run the same loop for the daily track.

## Risks and traps

- **Leakage.** Swiss basins are in every global model's training set. Mitigation: time holdout and
  report both seen-basin and unseen-time results.
- **ICON has no past.** Any model trained on reanalysis and run on ICON has a train/serve forcing gap
  (the same substitution problem Plan 183 documented). Measure it, do not assume it away.
- **Multi-resolution FI fit.** Confirmed blocker (see review findings). If FI cannot express it, file an
  FI issue; do not patch around it.
- **Fair comparison with BAFU.** BAFU gives five quantiles only; we compare quantile scores, not CRPS.
  BAFU's own issue times and lead grid must be matched.
- **Google GRRR is a reforecast, not operational history.** Its error is not what users saw. Label it.
- **Framing.** The owner allows results to leave the team (D4). A "we beat BAFU" claim could still
  affect the relationship with the office that is our only observation source; word it as a
  comparison, attribute the source, and the BAFU letter (Plan 111 G1) is an explicit gate before any external claim.
- **Licence.** BAFU and MeteoSwiss data are open with attribution; Google GRRR CC BY 4.0. BAFU forecast
  JSON licence request (Plan 111 G1) is still unsent; the archive is evaluation-only.
- **Few floods in the window.** See M1 minimum event count.
- **Mini is a staging host** with no separate backups; do not treat it as the record for results.
  Keep scoreboard inputs and outputs reproducible from archives.

## Owner decisions still needed

- **D7** — after M0 item 2: which route makes a multi-resolution model onboardable (SAP3 delivery,
  FI change, or single-branch model). I recommend SAP3 delivery plus asking Sandro; the owner confirms.
- **D5** — only if M0 shows the mini cannot train from scratch (the M4 Pro may suffice natively): which
  external compute to use.
- **D8** — only if M0 confirms a real ForecastInterface gap: the owner approves filing the drafted issue.
- **D6** — after M3: which metrics besides flood detection should count.

#### M3 result (2026-12-12; bar frozen at b7f66317c, not changed)

Run: 35 of 40 gauges (5 lost to missing truth or reanalysis days in the 210-day daily past), 193 issue times at most per gauge
(2026-09-10 to 2026-11-30 for most), 3 h grid, 36,166 scored rows at leads 0 to 24 h; 0 model failures; independent hand check of one
issue at one gauge agreed (inputs, stamps, units). Window dry: 9 independent events.

| 3 h grid, pooled, same sample | MAE m3/s | NSE | skill vs persistence |
|---|---|---|---|
| cmal_global_subdaily_PT (21 members pooled) | 12.4 | 0.954 | 0.279 |
| same, control member only | 12.7 | 0.952 | 0.261 |
| BAFU | 15.1 | 0.926 | 0.121 |
| persistence | 17.2 | 0.905 | |

Bar: accuracy **A** (per-gauge MAE ratio to BAFU, leads 0 to 24 h: median 0.83, 94 % of gauges at most 1.5, 80 % at most 1.25;
pooled 0.81; skill at 6 to 24 h median 0.23 against BAFU's 0.10; negative at 8 of 35 gauges). Floods: **not decidable** (9 events);
descriptive q50 POD 0.36, FAR 0.35 against BAFU 0.49 and 0.27, q75 POD 0.78 against 0.61. By the frozen table: provisional onboard for
evaluation only; re-run the same bar on a spring/summer 2027 window before any flood use. Split by the daily encoder's training
basins: 6 seen gauges median ratio 1.03, 29 not seen 0.82 (no sign of a boost from seen basins). Caveats: the model is fed observed
past discharge, BAFU's lead counts from its own older run (median age 1 h, mild advantage to the model); the past weather is a
stitched forecast; only one gauge (2215) is far worse than BAFU (ratio 3.5). Owner decides.

**Correction to the M3 result (2026-12-12, found by the Plan 805 B0 equality check; resolved the same day).** M3 ran
on the local aquacast clone at an old unmerged commit (`2aa099f`), not on the revision SAP3 pins (`fc772226`, also in the
mini image). On the pinned revision the same inputs gave clearly different forecasts at the large gauge 2009 (0 to 24 h MAE
71.8 against 33.7, bias −66 against −5 m3/s). **Cause (independent diagnosis): the pinned aquacast silently sets every
observed series to missing unless it carries an `available_at_us` column** (UTC epoch microseconds at which the value
became known); without it the model forecasts with no observed discharge and no error. It is not a time-zone or
day-alignment difference. With the column added (our runner, PR #786) the mini image reproduces the M3 table (mean
|dq50| 1.1 m3/s at 2009 and 0.11 at 2056, the level of sampling noise), so **the M3 result stands**. Still open for the
modeller: whether training put the 3-hourly bins on a CET clock (his statement: local time everywhere; our bins are UTC
with CET days for the daily branch, unchanged from M3) and the future `time_convention` key. Any SAP3 adapter that feeds
the pinned aquacast must pass `available_at_us` for observed discharge (Plan 805 Track A).
