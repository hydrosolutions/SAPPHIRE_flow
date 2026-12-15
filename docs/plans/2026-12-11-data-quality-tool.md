---
status: READY
ready_scope: Level 1 (read-only status board) and the boundary decision only. Levels 2-3, the consistent-series view, gauge link/zero-point tables and dataset transparency are NOT ready (separate plans; sign-in security review pending).
reviewed: 2026-12-11 two independent Claude reviews (both NEEDS CHANGES, small edits, all applied) plus a measurement and read-through check; READY set by orchestrator with owner go-ahead 2026-12-11
created: 2026-12-11
related: docs/plans/2026-12-10-level-correction-stage2.md
---

# Data-quality tool (operational hydrology data assistant), minimal and separate

Design only. READY scope: level 1 only. Owner decisions from the 2026-12-11 planning session.

## Why
CHWRR has no operational data manager that is useful for them (to be confirmed by their answer). The forecast tool must receive only a consistent runoff series; data-quality work happens before it, in a separate minimal tool.

## Decisions (owner)
1. **User:** a CHWRR hydrologist on duty at 06:00-06:30 who needs a status overview of all stations: what arrived overnight, what needs checking.
2. **"Needs checking" (minimum only):** no data arrived; readings failed QC; sensor disagrees with the manual gauge; a manual reading file is waiting or had conflicts; an exceptionally high reading (reuse the existing alert thresholds, no new check); fast-rising is out of the first version. Each station shows green/yellow/red with a one-line reason.
3. **Rollout:** level 1 look only; level 2 mark a value or period as bad with a note (excluded from forecasting, nothing deleted); level 3 apply level corrections (constant, level-dependent, and linear over time; every correction has start and end). Levels 2 and 3 write data and wait for the sign-in security review; level 3 also needs the writer role (Stage 2 plan M2-write).
4. **Hosting:** our server for now, built so it can move to CHWRR later (own tables; the corrected-series view is the only link to forecast).
5. **Scope:** only data that reaches us. Raw pre-filter sensor data is out of scope for this project; missing data is worded "no data received, cause unknown".
6. **Marked value:** the forecast sees a gap, never a filled value; discharge converted from a marked level is a gap too. Marks keep who, when, why.
7. **Gauge metadata:** automatic and manual gauges linked through a location; each may carry its own zero point (assumed same, status assumed/confirmed). The station list stays shared and read by both sides; only the tool edits the new link and zero-point tables.

## Boundary (recommended, owner agreed in principle)
- Same repository, own folder and own deployable service; forecast code may not import it (import-boundary test).
- Same database server; the tool owns its tables and is the only writer (the shared `sapphire_correction_writer` login, switched off until the owner enables it). The forecast system gets read-only access to one defined view of the consistent series.
- Transparency: every value in training and forecast datasets carries source (CHWRR or calculated), correction used and rating version.

## Scope of THIS plan
Level 1 plus the boundary decision only. Split into their own plans: gauge link and zero-point tables (Stage 2 owner answer 11), levels 2-3 (marking, correcting), dataset transparency (source, correction, rating version per value). Decision 7 is recorded here only so the boundary is complete.

## Level 1 first slice (read-only, can start after READY)
Endpoint: `GET /api/v1/networks/{network}/overview?view=summary` (`src/sapphire_flow/api/routes/api_network_overview.py:33-41`), called by the new service with a reviewer token (issued and stored per `docs/standards/security.md` reviewer tokens). The service reads no tables and writes nothing; the API's scope filtering applies. Per-station fields come from `water_level` / `discharge` `latest` (`api/network_overview_schemas.py:50-60`).

| Reason | Source | First slice |
|---|---|---|
| No data received | `latest.sample` is null, or `latest.sample.timestamp` is older than the overnight cutoff (tool setting; proposed default 12 h before the 06:00 check). The forecast freshness policy is NOT used: it covers forecast output only (`network_overview.py:884-900`) | yes |
| Failed QC | `latest_failed_at` / `newer_failed` (`network_overview.py:162-168`); `sample` holds eligible readings only, so failures show through these fields | yes |
| Above alert threshold | computed by the tool: `sample.value` against per-station `thresholds` (`:392`); the API supplies no flag | yes |
| Fast-rising reading | no existing field | OUT of first version (owner 2026-12-11); revisit if hydrologists miss it |
| Sensor vs manual gauge | needs the gauge link table | deferred |
| Manual file waiting / conflicts | importer is CLI dry-run only, no queryable record | deferred; needs an import-status record |

Level 1 spec (proposals, adjust in implementation review):
- Colour: red = no data or failed QC; yellow = above threshold; green otherwise; red wins over yellow; one-line reason shown.
- Parameters: water level and discharge, shown side by side; a station's colour is the worst of the two.
- Network id: the deployment's configured network (one setting).
- Query: `view=summary`; only `data_use` and `view` parameters are allowed; `provisional_rating` needs the reviewer token (`:66-67`). Use ETag/304 for repeat loads.
- Stack: own folder, FastAPI service rendering one server-side page, no new framework.
- Speed (measured 2026-12-11, local PostGIS, in-process, `view=summary`, 8 repeats): 21 stations median 0.34 s; 100 stations 1.44 s; 200 stations 2.89 s (worst 3.13 s); about 15 ms per station. The 2 s statement timeout is per SQL statement and nothing timed out at 200. Accepted for a once-a-morning board: no paging in level 1 (the endpoint has no station or group filter; adding one is a separate change), use ETag/304 for repeat loads and show a loading state. Real hosts and stations without recent data may be slower: re-measure on the deployment host after first deploy.
- Failed QC with no eligible reading: `latest.sample` is null and `newer_failed` is null, not false; read `latest_failed_at` directly and treat sample = null as "no data" unless `latest_failed_at` is set (then "failed QC").
- Thresholds are per parameter and unit: match each threshold to its own parameter before comparing.
- Reviewer-token check for `provisional_rating` is at about `:68-69` of the route file.

## Consistent series view (a level 2 deliverable, not level 1)
Until levels 2-3 exist the forecast reads what it reads today; level 1 adds no view. When built: columns station, timestamp, value, source (CHWRR or calculated), correction id, rating version, marked flag; same unit and time-grid conventions as observations. The forecast switches to the view behind a flag (default off) with a parity test (view equals today's series when nothing is marked). "Marked" and "calculated" stay distinct states, so calculated discharge on days without a CHWRR value (Stage 2 answer 3) is unaffected by marks.

## Writer role
Level 2 marks and level 3 corrections both go through `sapphire_correction_writer` (Stage 2 M2-write), unless the owner decides otherwise in the levels 2-3 plan; new tables of this tool get their own grants in a later migration. No second writer role (Stage 2 M2-write creates `sapphire_correction_writer`; this tool reuses it). Stage 2 gates authorisation by capability ("Correct data"), not by role name.

## Import boundary
A test at tests/unit/ asserting no module under src/sapphire_flow outside the tool's folder imports it, and the tool imports only shared types.

## Open
- CHWRR's answer on whether they have a data-management system with offset correction.
- Sign-in trial on staging and the owner-commissioned security review (gate for levels 2 and 3).
- Board is a standalone service (owner decision 2026-12-11). Reviewer noted a read-only list could start as a route in the existing API; owner chose standalone, so this stays.

## Level 1 implementation (2026-12-11)
Code: `src/sapphire_flow/dq_board/` (standalone FastAPI service; own folder inside the one package so it shares the repo's tooling and tests but is import-isolated, enforced by `tests/unit/dq_board/test_status_board.py::test_import_boundary`). It imports nothing from the rest of `sapphire_flow`: it parses the overview JSON itself.
Run: `DQ_API_BASE_URL`, `DQ_API_TOKEN` (reviewer token), `DQ_NETWORK`, optional `DQ_OVERNIGHT_CUTOFF_HOURS` (default 12), then `uvicorn sapphire_flow.dq_board.app:main --factory`. `/` is a loading shell; `/board` holds the table and reuses the cached body on a 304.
Rule: yellow when the value is strictly greater than the lowest threshold of the same parameter (equal is not above); the reason names the level and value. This holds only while all thresholds are ABOVE-direction (the API response carries no direction); if a direction field is added, filter to ABOVE first. `newer_failed=true` with a fresh sample is RED (a newer failed reading means check the station) and the reason says so. API errors, bad JSON or a malformed payload show 503. Compose overlay `docker-compose.dq-board.yml` (profile `dq-board`, off by default) and Caddy host block added; runbook in `docs/standards/cicd.md` § Station status board. Not done: re-measurement on the deployment host.
