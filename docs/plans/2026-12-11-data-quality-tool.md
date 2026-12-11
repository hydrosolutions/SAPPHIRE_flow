---
status: DRAFT
reviewed: 2026-12-11 one independent Claude review, NEEDS CHANGES, edits applied; not yet re-reviewed
created: 2026-12-11
related: docs/plans/2026-12-10-level-correction-stage2.md
---

# Data-quality tool (operational hydrology data assistant), minimal and separate

Design only. DRAFT: needs one independent review before READY. Owner decisions from the 2026-12-11 planning session.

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
- Same database server; the tool owns its tables and is the only writer (separate writer login, switched off until the owner enables it). The forecast system gets read-only access to one defined view of the consistent series.
- Transparency: every value in training and forecast datasets carries source (CHWRR or calculated), correction used and rating version.

## Scope of THIS plan
Level 1 plus the boundary decision only. Split into their own plans: gauge link and zero-point tables (Stage 2 owner answer 11), levels 2-3 (marking, correcting), dataset transparency (source, correction, rating version per value). Decision 7 is recorded here only so the boundary is complete.

## Level 1 first slice (read-only, can start after READY)
The new service calls the existing network-overview API (`src/sapphire_flow/api/network_overview.py`) with a reviewer token; it reads no tables itself and writes nothing, and respects the API's scope filtering. The freshness policy supplies "no data arrived overnight".

| Reason | Source | First slice |
|---|---|---|
| No data received | network-overview availability / freshness policy | yes |
| Failed QC | network-overview `qc_status`, `latest_failed_at`, `newer_failed` | yes |
| Above alert threshold | network-overview thresholds | yes |
| Fast-rising reading | no existing field (no rate-of-rise outside QC config) | OUT of first version (owner 2026-12-11); revisit if hydrologists miss it |
| Sensor vs manual gauge | needs the gauge link table | deferred |
| Manual file waiting / conflicts | importer is CLI dry-run only, no queryable record | deferred; needs an import-status record |

Known risk: network-overview missed its 1 s target at 160/200 stations; measure before relying on it for a whole country.

## Consistent series view (a level 2 deliverable, not level 1)
Until levels 2-3 exist the forecast reads what it reads today; level 1 adds no view. When built: columns station, timestamp, value, source (CHWRR or calculated), correction id, rating version, marked flag; same unit and time-grid conventions as observations. The forecast switches to the view behind a flag (default off) with a parity test (view equals today's series when nothing is marked). "Marked" and "calculated" stay distinct states, so calculated discharge on days without a CHWRR value (Stage 2 answer 3) is unaffected by marks.

## Writer role
Reuses `sapphire_correction_writer` from Stage 2 M2-write; new tables of this tool get their own grants in a later migration. No second writer role.

## Import boundary
A test at tests/unit/ asserting no module under src/sapphire_flow outside the tool's folder imports it, and the tool imports only shared types.

## Open
- CHWRR's answer on whether they have a data-management system with offset correction.
- Sign-in trial on staging and the owner-commissioned security review (gate for levels 2 and 3).
- Board is a standalone service (owner decision 2026-12-11). Reviewer noted a read-only list could start as a route in the existing API; owner chose standalone, so this stays.
