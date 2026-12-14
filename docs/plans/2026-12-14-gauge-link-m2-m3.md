---
status: DRAFT
created: 2026-12-14
parent: docs/plans/2026-12-11-gauge-link-and-zero-points.md
related: docs/plans/2026-12-11-data-quality-tool.md
---

# Gauge link M2-M3: set a zero point by operator command, use it, show sensor vs manual on the board

Design only. MVP: smallest thing that works, no deep hardening. No write route reachable by a person (sign-in security review not commissioned); the only write path is the operator command line, like the existing level-correction one. Every touchpoint below was read on origin/main at `09c59b7dd` (migrations through 0110), not copied from the parent plan.

## Goal
Automatic water-level data and manual gauge data are made consistent, so training data and forecast inputs agree. This plan delivers the part that needs no sign-in: record the confirmed sensor-to-curve offset and per-gauge zero points, use them in the read-only diagnosis, and let the morning board flag a sensor that disagrees with the manual gauge.

## What the code says now (verified; differs from the M1 plan in places)
- M1 is merged: migration `alembic/versions/0109_gauge_link.py`, tables `gauge_locations` / `gauge_zero_points` (`db/metadata.py:4208,4234`), `store/gauge_link_store.py` (`PgGaugeLinkStore.fetch_for_station`, read only), Protocol `protocols/gauge_link.py`, types `types/gauge_link.py`. Latest migration is now **0110** (`0110_level_correction_time_linear.py`), so the next free number is **0111** (re-check before writing).
- Only reader: `DiagnosisReader.gauge_link` (`api/level_correction_diagnosis.py:363`) feeding the response field `gauge_link` (`:229,552`). The docstring of `GaugeLinkOut` says "nothing in this preview uses it yet". The diagnosis always lists `ASSUMPTION_FEED_OFFSET_ZERO` (`:526`) and marks the automatic results `provisional` (`:542,547`). The suggestion marks mixed manual labels only (`level_correction_suggestion.py:101,144-152`).
- Nothing can write the two tables: PUBLIC revoked, runtime SELECT only, no writer grant, no guard (`0109:90`; touchpoint map "Gauge link and zero points").
- Existing operator pattern to copy: `cli/level_corrections.py` (dry run by default, `--apply`, one transaction, refuses unless `session_user = 'sapphire_operator'`, `SET LOCAL lock_timeout`), service `services/level_correction.py` (`resolve_run_principal`, `enforce_tenant_isolation`, one SYSTEM audit row with the operator handle in the detail), guards `WHEN (session_user = 'sapphire_operator')` (0103/0104), counted in `docker/bootstrap-roles.sql` (`operator_guard_ok`, ~line 1104-1120; operator table grants ~line 578), tested in `tests/integration/db/test_operator_grant_matrix.py`.
- An apply seam already exists: `services/level_correction_apply.py::check_stacks_on_proof_offset` refuses activation of a correction while the feed offset is unresolved or unacknowledged. It has no source for that offset today; `gauge_zero_points.feed_offset_m` is the natural one. This plan does NOT connect it (see open question 3).
- Board: `dq_board/status.py` is a pure classifier over the overview JSON (`classify_parameter`, `classify_station`); client `dq_board/client.py` calls `GET /api/v1/networks/{network}/overview?view=summary`; it imports nothing else from the package and an import-boundary test pins that. There is no sensor-vs-manual row.
- Overview: route `api/routes/api_network_overview.py`; assembly `api/network_overview.py` (`NetworkOverviewReader.read`, `SET LOCAL statement_timeout = '2s'` at `:209`, admission of 200 stations); the response item `OverviewStationResponse` is built at the end of `read`. There is a ready pattern for reviewer-only disclosure: `water_level_datum` is `Disclosed...` for `principal.can_review`, else `Undisclosed...`. The `latest` water-level sample mixes `measured` and `manual_import` sources (`store/observation_store.py:885-896`), so it must not be used as the "sensor" side of a comparison. Summary view still reads the 72 hourly slots internally (the reads are shared, only the output is omitted), so the baseline cost is not reduced by `view=summary`.
- Manual data: `manual_stage_readings` is restricted (excluded from the table browser); the API login can SELECT it (`tests/integration/db/test_manual_stage_import.py::TestWhoCanReadTheTable`), the worker cannot. The diagnosis reads it already (`DiagnosisReader.manual`, current rows `superseded_at IS NULL`).
- Measured speed (data-quality plan, local, `view=summary`): 21 stations 0.34 s, 100 stations 1.44 s, 200 stations 2.89 s; about 15 ms per station. The 2 s limit is per statement.

## Milestones

### M2a - operator command to set or confirm a zero point (size M)
Why first: without it the tables hold only backfilled `assumed` values, so M2b and M3 have nothing real to use.
- Migration 0111: grants and guards for the two tables for `sapphire_operator` (INSERT/UPDATE on `gauge_zero_points`, INSERT on `gauge_locations`, no DELETE, no TRUNCATE; guard triggers `WHEN (session_user = 'sapphire_operator')` that refuse a station outside the operator's tenant, a move of a row to another location, and writing `feed_offset_m` on the manual row (CHECK already refuses it)). Update `docker/bootstrap-roles.sql` operator grants and the `operator_guard_ok` count, `tests/integration/db/test_operator_grant_matrix.py`, the touchpoint-map entry. Add `AuditEventType.GAUGE_ZERO_POINT_SET` (`types/enums.py:456` area) and check whether the audit table has a CHECK listing event types (add to it in 0111 if so).
- `cli/gauge_zero_points.py` (`set` subcommand: `--tenant --network --station --kind automatic|manual [--zero-point-masl X] [--status assumed|confirmed] [--feed-offset-m Y] --operator --note`; dry run default, `--apply`) over `services/gauge_zero_points.py` (guard tenant like `services/level_correction.py::_guarded_station`; create the location row if the station has none; update the one row for that kind; one SYSTEM audit row with old and new values and the operator handle). Write side of `GaugeLinkStore` is a new Protocol `GaugeLinkWriter` with `PgGaugeLinkWriter`, so the read store keeps the "read-only" statement in its docstring.
- Rules: a value is only `confirmed` if finite and `zero_point_masl` is set; `--feed-offset-m` only with `--kind automatic` and `|x| <= 1.0` (CHECK mirrors it); confirming an automatic row whose `zero_point_masl` differs from `stations.water_level_datum_masl` needs `--note` (parity rule from the M1 plan, enforced at write time, no separate job).
- Out: any route, any screen, deleting rows, history table.

### M2b - use the confirmed offset in the diagnosis and suggestion (size S-M)
- Diagnosis: when the automatic row is `confirmed` and `feed_offset_m` is not null, add the offset to the automatic series in the rating frame (`reader.automatic` result, before pairing and the discharge comparison), drop `feed_offset_assumed_zero` from `assumptions`, drop the `binding_not_read` gap's offset caveat text for that case, and clear `provisional` on the automatic stage and series results. Otherwise output stays byte-identical. Sign convention: rating-frame stage = stored stage + `feed_offset_m` (matches the "raw stage plus an effective offset" wording in `RATING_FRAME_NOTE`); the implementer confirms the sign against the feed-to-curve binding definition before coding and states it in the field description.
- Suggestion: `mixed_manual_datums` additionally fires when the two zero points both exist and differ by more than 1 cm, or the manual row is `assumed` while the automatic is `confirmed`. This needs `build_suggestion` to read the link (`reader.gauge_link`), a new read there only.
- Contract: additive only. New optional field `gauge_link.automatic.feed_offset_applied: bool` is NOT needed: `assumptions` and `provisional` already say it. Regenerate `docs/api/level-correction-openapi.json` only if a schema changes (expected: none).
- Out: effect on forecasts or training (open question 3).

### M3 - board row "sensor vs manual" (size M)
API side (new additive field on the overview station item):
- `OverviewStationResponse.manual_gauge_check`, present only for `principal.can_review` and only for stations with a manual `gauge_zero_points` row; otherwise absent (use `exclude_if` as `period_definition` does) so existing clients are unaffected. Fields: `latest_manual_at`, `difference_m` (sensor minus manual, after the M2b offset when confirmed; null when no sensor reading within the pairing window), `pair_gap_minutes`, `zero_points` (`same` / `differ` / `unknown`), `datum_status` (`assumed` / `confirmed` of the manual row). It carries a difference and times, not the manual stage values themselves (restricted data).
- One extra batched read in `NetworkOverviewReader.read` (own statement, so the 2 s limit applies to it alone), new method on `PgGaugeLinkStore`-neighbour `PgManualCheckStore` (read only): (1) latest current manual reading per station among the roster ids that have a manual gauge row and a reading in the last 7 days (`DISTINCT ON (station_id) ... ORDER BY timestamp DESC`, served by `uq_manual_stage_readings_current`); (2) for those, one `LATERAL` lookup of the nearest measured water-level reading within 60 min, same eligibility as `DiagnosisReader.automatic` (source measured, QC passed/raw/unchecked, `unit_read_predicate`). Both bounded by the 200-station admission.
- Speed budget: at most +0.3 s at 200 stations with 200 manual-gauge stations (stays under the 3.13 s worst case already accepted), and zero added cost for stations without a manual gauge. Measure at 21, 100 and 200 locally in the same way as the earlier numbers before merge; if the added statement exceeds 0.3 s, stop and report instead of tuning.
- Board side (`dq_board/status.py`): new reason "sensor differs from manual gauge by X m" at yellow when `abs(difference_m) > limit` (setting `DQ_MANUAL_DIFF_LIMIT_M`, proposed default 0.10 m, see open question 1); shown only if `latest_manual_at` is within 7 days; `zero_points = differ` with `datum_status = assumed` is shown as the reason "gauge zero points not confirmed" only when the difference also exceeds the limit (so unconfirmed datums do not colour every station). Never red (the minimum red rules stay no data / failed QC). A missing field (non-reviewer, no manual gauge, older API) means no row, never an error. The board still reads no tables and keeps its import boundary.
- Out: "manual file waiting / conflicts" (needs an import-status record; stays deferred); fast-rising; any marking.

## Contract changes (all additive)
- Overview station item: optional `manual_gauge_check` (reviewer only). API contract doc and the overview map-contract drift test updated.
- Diagnosis: no schema change; behaviour change only when a confirmed offset exists.
- New CLI `gauge_zero_points`; new audit event type; migration 0111 (grants/guards only, no column change).

## Tests (red-first: write the test, see it fail for the stated reason, then implement)
M2a
- Unit service: set on a station of another tenant is refused (fails before: no service). Confirming without a zero point is refused. Offset on the manual row refused. Offset above 1 m refused. Audit row written with old and new values; dry run changes nothing.
- Integration (`tests/integration/db/`): operator can insert/update, cannot delete or truncate; API and worker roles still cannot write; guard refuses a cross-tenant station; `operator_guard_ok` count matches; grant-matrix entries.
- Parity rule: automatic zero point confirmed with a value different from the station datum and no note is refused.
M2b
- Diagnosis with a confirmed offset: automatic series shifted by exactly the offset, `feed_offset_assumed_zero` absent, automatic results not provisional (fails today: always provisional). Diagnosis with `assumed` or null offset: JSON byte-identical to today. Boundary: offset exactly 1.0 m.
- Suggestion: zero points differing by 1.1 cm fires `mixed_manual_datums`; 1.0 cm does not; manual `assumed` with automatic `confirmed` fires; no link row changes nothing.
M3
- Store (integration): returns the latest manual per station, pairs the nearest measured reading within the window, ignores a `manual_import`-source observation and a failed-QC reading, ignores a manual reading older than 7 days, returns nothing for a station without a manual gauge row.
- API: reviewer sees `manual_gauge_check`; non-reviewer and token without review role get no field and an unchanged body; ETag unchanged for non-reviewers; difference applies the confirmed offset. Contract/drift test updated.
- Board (unit): above limit yellow with the stated reason; exactly at limit green; manual older than 7 days no row; field absent no row; unconfirmed zero points only mentioned when over limit; yellow never overrides red. Import-boundary test still passes.
- Performance: measurement script/test at 21, 100, 200 stations, result recorded in the PR description; fail the plan if +0.3 s is exceeded.

## Explicitly out of scope
Any HTTP route or screen that writes; sign-in; marking or correcting values (levels 2-3); history table; changing `stations.water_level_datum_masl` or any QC/rating/forecast/training consumer; applying a confirmed offset to forecast inputs or training data; wiring `check_stacks_on_proof_offset`; manual-file-waiting row; raising the 200-station cap; non-reviewer disclosure of manual values.

## Risks
- The overview is the hot path for everyone; the extra read is skipped when the principal cannot review and when no station has a manual gauge. Cost is measured, not assumed.
- Sign or frame mistake in the offset would silently shift the diagnosis: M2b starts with the sign check and a test that pairs the shifted series against a known manual reading.
- Operator-only writes mean values change only when an operator runs the command; acceptable for MVP, matches level corrections.
- The board's limit is a hydrology number the owner has not set.

## Open questions for the owner (plain language, with a recommendation)
1. How far apart may the automatic gauge and the manual gauge be before the morning board shows a yellow warning? Recommendation: 10 cm, adjustable in a setting, shown only when a manual reading from the last 7 days exists.
2. Should the manual-gauge comparison be visible only to hydrologists with review rights, and show only the difference, not the manual readings themselves? Recommendation: yes, because the manual readings are restricted delivered data.
3. When the sensor offset is confirmed, should it be applied only to the preview a hydrologist sees now, or also be used when level corrections are later switched on for forecasts and training? Recommendation: preview only now; when corrections go live, use the same stored offset as the single source so training and forecast stay consistent (a separate, later change that needs your go-ahead).
4. Who sets and confirms the zero points until a signed-in screen exists? Recommendation: an operator (admin) runs the command on the hydrologist's written instruction, with the instruction text recorded in the note.
5. Is a zero point difference between the two gauges ever expected at real stations (for example a staff gauge on a different datum)? Recommendation: assume not for now; the check flags a difference larger than 1 cm for the hydrologist to look at, and nothing is corrected automatically.
