---
status: READY
ready_scope: M1 only (tables, backfill, read-only store, diagnosis gauge_link field). M2-M4 NOT READY.
created: 2026-12-11
parent: docs/plans/2026-12-10-level-correction-stage2.md
related: docs/plans/2026-12-11-data-quality-tool.md
---

# Gauge link and zero-point tables (minimal)

Design only. READY scope: M1 only (M2, M3, M4 are NOT READY; M4 waits for the sign-in security review). Implements Stage 2 owner answer 11 and data-quality plan decision 7. MVP: minimum effort, no screen, no write route.

## Owner decisions (fixed)
1. Gauge zero points get their own metadata table.
2. Automatic and manual gauges are linked through a LOCATION.
3. Each gauge can carry its own datum; for now assumed the same, with status `assumed` / `confirmed`.
4. The data-quality tool is the only editor of the new tables; the station list (`stations`) stays shared and read by both sides.
5. Read-only parts and preparation go ahead now; any screen write waits for the sign-in security review.
6. (Owner 2026-12-11) The station column `water_level_datum_masl` stays the reference for the rating conversion; the new rows store per-gauge zero points and the tool adjusts the difference between the gauges. Replacing the station column is a later, separate plan.
7. (Owner 2026-12-11) No history table: current value plus an audit row per change.

## Current state
- One datum per station: `stations.water_level_datum_masl` (`db/metadata.py:304`), gauge type `water_level_gauge_type` (`:307-311`), bridge-sensor elevation `water_level_sensor_masl` (`:316`); CHECK that a gauge type needs a datum (`:411`). Fed by onboarding config and `cli/create_station.py`; read by QC (`services/qc_datum.py`) and the load CLI. These must not change behaviour.
- The manual gauge has no identity of its own: `manual_stage_readings` is keyed by `station_id` (`db/metadata.py:3952-3970`) and carries a per-delivery label `stage_reference IN ('assumed_same_as_rating','confirmed_same_as_rating')` (`:3968`, CHECK `:3992`). Writers: `services/manual_stage_import.py:54,133,198`, `store/manual_stage_store.py:46-88`; a delivery must keep one label.
- The automatic series' sensor-to-curve offset is assumed 0: `api/level_correction_diagnosis.py:44-53` (`RATING_FRAME_NOTE`, `ASSUMPTION_FEED_OFFSET_ZERO`); this is why automatic results carry `provisional` (`:119,151,171,503`). The suggestion marks mixed labels only: `api/level_correction_suggestion.py:61,101,129` (`mixed_manual_datums`).
- Level-1 board (`dq_board/`) reads only the overview API; its "sensor vs manual" row is deferred pending this table (`2026-12-11-data-quality-tool.md`, level 1 table).
- Latest migration on origin/main: `alembic/versions/0108_level_correction_evidence.py`. Next is 0109; re-check against open branches before writing it.

## Design (two tables, one migration 0109)
Not a station copy: the location points at the existing station row, which stays the shared record.

`gauge_locations`: `id uuid pk default gen_random_uuid()`, `tenant_id uuid not null`, `station_id uuid not null unique`, with `FOREIGN KEY (station_id, tenant_id) REFERENCES stations(id, tenant_id)` (the existing `uq_stations_id_tenant_id`, `db/metadata.py:422`; same pattern as `:598`, `:1388`), so a location's tenant cannot differ from its station's; backfill takes `tenant_id` from `stations`; the station (the station the automatic feed and the manual readings are keyed on), `name text null`, `created_at timestamptz not null`.

`gauge_zero_points`: `id uuid pk`, `location_id uuid not null fk gauge_locations`, `gauge_kind text not null CHECK IN ('automatic','manual')`, `zero_point_masl double null` (null = unknown), `datum_status text not null CHECK IN ('assumed','confirmed')`, `feed_offset_m double null` (sensor-to-curve offset; automatic row only), `note text null`, `updated_by text not null`, `updated_at timestamptz not null`.
- UNIQUE `(location_id, gauge_kind)`; CHECK finite for both doubles; CHECK `feed_offset_m IS NULL OR gauge_kind='automatic'`; CHECK `abs(feed_offset_m) <= 1.0` (same bound as `level_corrections`, `ck_level_corrections_bounds`, `db/metadata.py:4150`); CHECK `length(btrim(updated_by)) > 0`.
- Current values only, no history table (MVP). Changes are audited by the existing SYSTEM audit row the future tool writes; history is out unless the owner asks.
- Deliberately NOT here: an "assumed same" flag (derivable: both rows equal), time validity of a datum (out, one value per gauge).

Grants: M1: `REVOKE ALL ON both tables FROM PUBLIC`; the runtime login gets SELECT only. `sapphire_correction_writer` does not exist in code yet (plan docs only; Stage 2 M2-write creates it and this plan reuses it), so M1 adds NO write grant and NO guard; M4 adds the writer role, its grants, the `session_user` guard triggers (pattern of migration 0104, `WHEN (session_user = 'sapphire_operator')`), the bootstrap guard count and the grant-matrix entries. Follow the new-table checklist in `docs/touchpoint-maps.md` (§ Level corrections: guard triggers and bootstrap count, `test_operator_grant_matrix.py`, column-ACL tests, blanket-SELECT exclusion, `_PROTECTED_INPUT_TABLES`, `test_tables_protected_storage.py`); decided: NOT protected (elevations and labels only, no names; `note` is short free text, no personal data).

## Migration and backfill (no behaviour change)
In 0109, idempotent SQL, no application code:
1. One `gauge_locations` row for every station that has a non-null `water_level_datum_masl` OR any `manual_stage_readings` row.
2. `automatic` row: `zero_point_masl = stations.water_level_datum_masl`, `datum_status='assumed'`, `feed_offset_m = NULL` (unknown, not 0).
3. `manual` row, only where manual readings exist: same elevation (NULL if the station datum is NULL; the row is still created), status `confirmed` iff there is at least one current (`superseded_at IS NULL`) reading and every current reading label is `confirmed_same_as_rating`, otherwise `assumed`.
4. `stations.water_level_datum_masl` and the readings' `stage_reference` column stay, untouched and still authoritative for every existing consumer (QC, load CLI, importer, evidence). Nothing existing reads the new tables, so rollout changes no output. Downgrade drops both tables.
Decided (owner): the station column stays the rating datum and the tool edits only gauge-specific differences; in M2 a parity test fails when the two automatic values differ without a note.

## Read consumers
- Diagnosis (`level_correction_diagnosis.py`): reads the two rows; response gains `gauge_link` (location id, both zero points and statuses). `feed_offset_m` is the sensor-to-curve offset only and never replaces the station datum. If it is non-null and the automatic status is `confirmed`, it is applied in the rating frame, `ASSUMPTION_FEED_OFFSET_ZERO` is dropped and the automatic `provisional` flag clears; otherwise today's text stays. This is how the "provisional" banner is addressed.
- Suggestion (`level_correction_suggestion.py`): `mixed_manual_datums` additionally fires when the two zero points differ by more than a small tolerance (proposed 1 cm) or the manual status is `assumed` while the automatic is `confirmed`; today's per-delivery label check stays. A difference between zero points is shown as a stated structural offset to the hydrologist and is never silently folded into a suggestion.
- Board "sensor vs manual" row (`dq_board`): needs only "does this station have a linked manual gauge" and "is the latest pair outside a limit". Recommend it reads the existing diagnosis route for stations with a manual gauge (list from the new `gauge_link`), not the tables, to keep the board table-free. Proposed limit set in the board milestone; out of scope here.
- Not consumers (must not change): QC datum, forecast, rating conversion, training, evidence.

## Milestones
**M1 (preparation, can start once READY; no write path).** In: migration 0109 + `db/metadata.py` mirror, backfill SQL, grants (PUBLIC revoked, SELECT for runtime only; no write grant, no guard), read-only store `store/gauge_link_store.py` + Protocol in `protocols/gauge_link.py`, `GET` field `gauge_link` in diagnosis, touchpoint-map entry. Out: any route or CLI that writes the tables, the diagnosis offset application, the board.
**M2 (read use, after M1).** In: diagnosis applies a confirmed offset and drops the assumption; suggestion tolerance rule; station-column parity test. Out: writes.
**M3 (board row, after M1 and the board's own plan slice).** In: the "sensor vs manual" row through the diagnosis route. Out: new thresholds beyond one proposed limit.
**M4 (write, WAITS for the sign-in security review and the tool's levels 2-3 plan).** In: tool-only edit of zero points and status via `sapphire_correction_writer`, audit row per change. Out until reviewed. Interim, nothing edits these tables after the backfill (values are all `assumed`), which is acceptable: it matches today's behaviour.

## Tests
- Migration: upgrade on a database with stations (with and without datum, with mixed/confirmed deliveries) gives the expected rows; second run no-op; downgrade clean. Each CHECK rejected by an integration test (`tests/integration/db/`).
- Backfill equivalence: the diagnosis and suggestion JSON for fixture stations is identical before and after M1 apart from the added `gauge_link` field; update the response-schema / OpenAPI snapshot test and `docs/api/level-correction-openapi.json` (drift test) for the new field.
- M2: confirmed finite offset removes `feed_offset_assumed_zero` and shifts the automatic series by exactly the offset; null or `assumed` leaves today's output byte-identical; tolerance rule tested at the boundary.
- Grant-matrix, column-ACL and storage-protection tests per the checklist; import-boundary test still passes.

## Risks
- Two sources of the datum (station column and zero-point row) can drift: contained by the parity test and by keeping the station column authoritative until the owner decides otherwise.
- Backfilling `confirmed` from labels could overstate certainty: it only repeats what the hydrologist already stated at import.
- Applying a confirmed offset changes what hydrologists see in the diagnosis (not forecasts); only possible once the tool writes values, so M2 has nothing to apply until M4.
- Migration number collision with parallel branches: re-check on origin/main before M1.
- The tool must stay the only editor: no other writer is granted; a grant test pins this.

## Review
2026-12-11 one independent Claude review, NEEDS CHANGES (plan text only); all edits applied, both owner questions answered and folded in (decisions 6 and 7). No open owner questions.
