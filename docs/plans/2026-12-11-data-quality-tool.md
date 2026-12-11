---
status: DRAFT
created: 2026-12-11
related: docs/plans/2026-12-10-level-correction-stage2.md
---

# Data-quality tool (operational hydrology data assistant), minimal and separate

Design only. DRAFT: needs one independent review before READY. Owner decisions from the 2026-12-11 planning session.

## Why
CHWRR has no operational data manager that is useful for them (to be confirmed by their answer). The forecast tool must receive only a consistent runoff series; data-quality work happens before it, in a separate minimal tool.

## Decisions (owner)
1. **User:** a CHWRR hydrologist on duty at 06:00-06:30 who needs a status overview of all stations: what arrived overnight, what needs checking.
2. **"Needs checking" (minimum only):** no data arrived; readings failed QC; sensor disagrees with the manual gauge; a manual reading file is waiting or had conflicts; an exceptionally high or fast-rising reading (reuse the existing alert thresholds, no new check). Each station shows green/yellow/red with a one-line reason.
3. **Rollout:** level 1 look only; level 2 mark a value or period as bad with a note (excluded from forecasting, nothing deleted); level 3 apply level corrections (constant, level-dependent, and linear over time; every correction has start and end). Levels 2 and 3 write data and wait for the sign-in security review; level 3 also needs the writer role (Stage 2 plan M2-write).
4. **Hosting:** our server for now, built so it can move to CHWRR later (own tables; the corrected-series view is the only link to forecast).
5. **Scope:** only data that reaches us. Raw pre-filter sensor data is out of scope for this project; missing data is worded "no data received, cause unknown".
6. **Marked value:** the forecast sees a gap, never a filled value; discharge converted from a marked level is a gap too. Marks keep who, when, why.
7. **Gauge metadata:** automatic and manual gauges linked through a location; each may carry its own zero point (assumed same, status assumed/confirmed). The station list stays shared and read by both sides; only the tool edits the new link and zero-point tables.

## Boundary (recommended, owner agreed in principle)
- Same repository, own folder and own deployable service; forecast code may not import it (import-boundary test).
- Same database server; the tool owns its tables and is the only writer (separate writer login, switched off until the owner enables it). The forecast system gets read-only access to one defined view of the consistent series.
- Transparency: every value in training and forecast datasets carries source (CHWRR or calculated), correction used and rating version.

## Level 1 first slice (read-only, can start after READY)
Status board over existing data: ingest freshness, existing QC results, existing alert thresholds. No new writes. The sensor-vs-manual and manual-file-waiting rows follow once the gauge link table exists.

## Open
- CHWRR's answer on whether they have a data-management system with offset correction.
- Sign-in trial on staging and the owner-commissioned security review (gate for levels 2 and 3).
- Whether the board lives inside the admin dashboard mockup or stands alone (recommended: standalone page of the new service).
