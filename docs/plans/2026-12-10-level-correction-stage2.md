---
status: READY
ready_scope: M2-read, M4a and M6a (all three merged: M2-read #774, M4a #778, M6a) M2-write (independently reviewed 2026-12-15 at f5c1988d6; merged #811) and M2c (independently reviewed in this exact text, 2026-12-15, at e9f0b67ef; PROTECTED change: needs independent Claude + Codex patch reviews and owner PR approval); and M2d (independently reviewed in this exact text, 2026-12-15, at 387846a02; PROTECTED change: needs independent Claude + Codex patch reviews and owner PR approval). M6b, M6c, M6d are NOT READY. Corrections are not enabled until sign-in M5 (staging activation) plus R5 (see the sign-in plan).
created: 2026-12-10
parent: docs/plans/2026-12-09-level-correction-alignment.md
related: docs/plans/2026-12-09-local-human-sign-in.md
---

# Level correction, Stage 2: review, suggest, enter, apply

> Pointer (2026-12-19): the live-use chain (confirm, worker reader, forecast water level, thresholds) is planned in [2026-12-19-level-correction-forecast-level.md](2026-12-19-level-correction-forecast-level.md). It narrows and replaces M6b; M6c and M6d are shelved for the MVP.

Design. READY scope is limited to M2-read, M4a, M6a (merged) and M2-write (reviewed 2026-12-15); no agent may implement any other milestone. The sign-in plan is READY and its M2-M4 are merged; the correction-writing login (R5) is an M2-write exit item. Corrections are not enabled until sign-in M5 (staging activation) plus R5. Note: "M5" means different things in three plans (sign-in M5 = staging activation; alignment-plan M5 = recompute; this plan's old M5, manual reading entry, is superseded). M6a changes the live capture guard and a SECURITY DEFINER function: its implementation needs independent Claude + Codex patch reviews and the owner approves the PR. Stage 1 (manual stage table,
CHWRR reference discharge table, `level_corrections` table with the pure apply
function, read-only diagnosis endpoint) is merged. Stage 2 makes corrections
usable by people and, last, effective in the live paths.

**Renumbering.** The parent plan's Stage 2 list used M2/M4a/M5/M6 for other
things. This plan uses the owner's new labels; mapping:

| This plan | Parent plan label |
|---|---|
| M2 reviewer screen and API (view, add, end) | M4a write routes |
| M4a automatic suggestions | new |
| M6 link into rating, training, forecast (split M6a-M6d below) | M2 apply + M5 recompute |

## Decisions carried in (not reopened)

- Three capability bundles only: Hydrologist (hydrologist + consultant) = View +
  Review + Correct data; Lead (shift lead + head) = Hydrologist + Publish
  ("Manage" dropped as a bundle 2026-12-16); Administrator. Code checks capabilities, never role names. Owner
  decision 2026-12-15: hydrologists may apply corrections (supersedes the earlier
  "Leads may correct during testing").
- Own sign-in; nothing depends on the CHWRR identity provider.
- Raw data never modified. Records are add and end only; a change is end plus
  add in one transaction. Hydrologists must see discharge next to stage.
- CHWRR daily discharge is the training truth. Discharge converted from stage is
  comparison and gap-filler only and never overrides a CHWRR value.
- MVP: defer hardening and refactoring; proportionate review. No production
  deployment exists, so staging is the only live target.

## What real-data dry runs taught us (drives the design)

1. The offset suggestion is unstable across windows (station 280: sub-window
   offsets 0.019 to 0.041 m, range 0.022 m, all the same sign; station 450:
   0.004 to 0.008 m, small against sensor noise). So a suggestion shows its
   spread across sub-windows and can say "no correction justified".
2. The diagnosis default window is relative to now, so it is empty for
   historical data. The API needs an explicit period or an overlap default.
3. Results are PROVISIONAL because the feed offset is assumed 0; the banner stays
   until the feed-to-curve binding is proven for the station.
4. Residual clamp +-1 m (superseded by M2d: 4 m); linear recommended only when its residual spread is
   below 0.8x the constant's. Both stay as shipped.
5. 5-minute automatic readings are not checked by QC yet (owner threshold
   decision pending); suggestions on them are labelled "unchecked inputs".

## Facts checked against origin/main (b85bd0f5c, 2026-12-10)

- `sapphire_api` has SELECT only on `level_corrections`, `manual_stage_readings`,
  `reference_daily_discharge` and its delivery ledger
  (`docker/bootstrap-roles.sql`). INSERT/UPDATE on them belong to
  `sapphire_operator` only, and the 0103/0104/0105 guard triggers fire only
  `WHEN session_user = 'sapphire_operator'` (0104 line 103). So an API write
  today would be rejected by grants and, if granted, would bypass the overlap,
  tenant and end-only guards.
- `manual_stage_readings` (0103): `delivery_id`, `source_file`, `stage_reference`
  (CHECK `assumed_same_as_rating` or `confirmed_same_as_rating`), `imported_by`,
  `imported_at` all NOT NULL; `superseded_at`/`superseded_by_delivery_id`; unique
  current row per station and timestamp; operator-only guards.
- `stations.discharge_source` CHECK is `IN ('manual_converted',
  'corrected_automatic')`, default `manual_converted` (0104 lines 182-185).
- Training (`services/training_data.py` ~line 449) reads `fetch_observations` for
  the target parameter, `qc_passed`, with no source filter. What it reads today
  for a Nepal station is therefore whatever `qc_passed` discharge rows exist,
  most likely the DHM import's `manual_import` rows
  (`cli/import_dhm_delivery.py`, `source=MANUAL_IMPORT`); unverified per station.
- Conversion sites re-checked (lines moved since the parent plan): live
  `rating_derived.py:135`, `provisional_discharge.py:127`,
  `station_rating.py:148-154`, inverse `forecast_peak_comparison.py` (converter
  built at 310); also `import_dhm_delivery.py:339`, `rating_delivery.py:187`
  (the parent plan cited 144; re-check), `store/rated_threshold_codec.py:80`,
  `services/skill/rated_thresholds.py:88`, `level_correction_diagnosis.py:554-660`
  (preview only).
- `docs/workflow.md` does NOT exist on origin/main and no file named workflow,
  orchestration or review-protocol of that kind exists at another docs path
  (`docs/standards/orchestration.md` is about Prefect flows;
  `docs/publication/paper-0/review-protocol.md` is unrelated). AGENTS.md still
  points at it, so the pointer is stale. Not fixed here; flagged for the owner.

## Dependencies and what can be built now

| Piece | Needs sign-in (M2-M4 merged; M5 = staging activation; R5 for writes)? | Buildable now on existing token auth? |
|---|---|---|
| M2 read side | No | Yes (reviewer/admin tokens, like the diagnosis route) |
| M2 write routes | Yes for verified-person attribution and browser use | Backend and tests with an injected test principal; writer login off until R5 enable |
| M4a suggestions (on demand, no table) | No | Yes |
| M6a evidence and function changes, no activation | No | Yes |
| M6b apply behind activation | Activation and source routes need the same principal as any lead write | Code yes; switching on waits for sign-in and review |
| M6c training source | No (but needs owner answers) | Yes after gate |
| M6d recompute | No | Yes |

**Migrations.** The head is 0111 (0108 evidence, 0109 gauge_link, 0110
time-linear, 0111 gauge zero-point guards). M2-write's "API write grants and
guards" migration is numbered `0112 or later, at merge`. Later ones, numbered at
merge: M6b/M6c (discharge_source CHECK, only if the owner says yes to new
values), M6d (archive key per correction id), and the 0095 function replacement
in M6a. M2 read, M4a: none.

Ordering: M2 read and M4a in parallel (merged); M2 write migration + routes (writer login off by default); M6a -> M6b; M6c only after its gate; M6d; sign-in wire-up as
it clears. No single-reading correction layer (owner answer 9).

## M2. Reviewer screen and API: view, preview, add, end

Two milestones: **M2-read** (no migration, buildable now) and **M2-write**
(migration 0112 or later, behind R5).

### M2-read: list, one record, diagnosis, discharge preview

New routes under `/api/v1/stations/{id}/level-correction`, REVIEW class, reviewer
and admin tokens (and, later, the Hydrologist capability), station scope and
tenant isolation like the diagnosis route:
- `GET .../records` lists records (open and ended); `GET .../records/{record_id}`
  returns one. Response schema: the `level_corrections` columns of decision 3
  (method, parameters, checked range, `valid_from/valid_to`, basis, fit period,
  `stacks_on_proof_offset`, `confirmed_by/at`) plus `requested_by`, `reason`,
  `surveyed_by`, `survey_date`. The free-text reasons and names are visible to
  every reviewer-class caller of that station; that is intended (Hydrologists
  must see why a correction exists) and the table stays excluded from consumer
  routes and the table browser.
- The existing diagnosis route gains an optional overlap default: with no
  `from`/`to` it uses the overlap of manual and automatic series.

The discharge preview is NOT a separate route: it is the `discharge` block of
the diagnosis response (`discharge.reference` = `chwrr_daily_discharge`,
`discharge.series` with series `manual`, `automatic_raw`, `automatic_corrected`,
and `discharge.effect`).

*What the response already carries (use these exact names).* Provisional status
is the `provisional: bool` field on the stage, section and effect objects;
unchecked automatic inputs are visible as the counts in
`automatic_by_qc_status` (for example RAW readings); the feed-offset gap is the
gap code `binding_not_read`; other gaps include `non_finite_readings_excluded`.
There is NO gap code named "unchecked inputs" today. If the screen needs one, a
new gap code `unchecked_inputs` (emitted when `automatic_by_qc_status` holds
`RAW` or `QC_UNCHECKED` readings; main reads `QC_PASSED`, `RAW` and
`QC_UNCHECKED`) is NEW code in M2-read, with its own test.

*Large windows.* The diagnosis already enforces `MAX_WINDOW` = 400 days. An
overlap default longer than 400 days returns 422 telling the caller to pass
`from`/`to` (it does NOT clamp, so the default never silently shrinks). An overlap
above `MAX_AUTOMATIC_READINGS` (200_000) raises
`DiagnosisLimitError`, which the route returns as 422 telling the caller to
narrow `from`/`to`. The overlap default must not silently shrink the window: if
the overlap exceeds the cap the default itself returns that 422 (it does not pick
a sub-window). Test: a station with 200_001 automatic readings in the overlap
returns 422; 200_000 returns data.

*Bounds query.* The overlap default needs a bounds query using the
station/timestamp index and a bounded scan, within the 20 s statement timeout. On
timeout it returns an explicit error ("overlap could not be determined, pass from
and to"), never an empty window. Test with a forced timeout and with a series
sized just under the cap.

*Contract file.* `docs/api/level-correction-openapi.json`, generated from
`app.openapi()` filtered to the `/api/v1/stations/{id}/level-correction` prefix.
It holds only routes that exist, so each milestone regenerates it (M2-write
adds its routes then). The test copies `tests/unit/api/test_map_contract.py`;
drift fails in both directions.

Acceptance tests (M2-read).
1. Reviewer reads; a consumer token and an out-of-scope or other-tenant station
   get nothing (404/403 as the diagnosis route).
2. List and one-record routes return the schema above, ended records included;
   an unknown record id is 404.
3. Diagnosis without `from`/`to` on historical-only data returns the overlap
   window; an overlap longer than 400 days returns 422; over the reading cap
   returns 422 with a narrow-the-window message; forced
   bounds timeout returns the explicit error.
4. `discharge.reference == chwrr_daily_discharge` and `discharge.series` holds
   `manual`, `automatic_raw` and `automatic_corrected`; the response has
   `provisional: true` on the automatic series, `automatic_by_qc_status` counts
   and the `binding_not_read` gap; the new `unchecked_inputs` gap appears when
   `RAW` or `QC_UNCHECKED` readings are present and not otherwise.
5. Contract test, both directions; read-only route-matrix pin; database
   unchanged after any request apart from the token stamp.

### M2-write: add, end, preview-to-save (after M2-read)

**Write side (migration 0112 or later, numbered at merge; HIGH RISK: authorization, grants, live DB).**

M2-write OWNS creating `sapphire_correction_writer`; the gauge-link and data-quality-tool plans reuse it. Scope also includes the time-linear write route (M-T2, see `2026-12-12-level-correction-time-linear.md`): the 12-field `linear_time` evidence record, and regeneration of the contract file. Per the time-linear plan, the end date is required for `linear_time` only (no "end early" for that shape); other methods keep today's optional end. M-T2 acceptance tests: the `linear_time` record round-trips as the 12-field evidence; `offset_end_m` is rejected on `constant` and `linear`; a `linear_time` add without an end date is refused; "end early" on a `linear_time` record is refused.

*Writer role (F1).* The 0104 guards fire `WHEN (session_user =
'sapphire_operator')`. `SET ROLE` does not change `session_user`, and a NOLOGIN
role can never be one. So the writer is a separate LOGIN role,
`sapphire_correction_writer`, with its own connection pool and its own
convergence block in `docker/bootstrap-roles.sql` modelled on the
operator's (Plan 510 block, ~1016-1100, but see the R5 rule below on login: create-if-missing, attribute
normalisation, membership revocation, owned-object check, REVOKE-all baseline,
then explicit grants). `SET ROLE` and `SET SESSION AUTHORIZATION` are forbidden
for this path (a unit test greps the writer pool code, and an integration test
shows a `SET ROLE` write is not guarded). `sapphire_api` stays read-only.

*Guards and the operator_guard_ok check (F2).* `operator_guard_ok`
requires every guard trigger's WHEN text to equal exactly the
operator predicate, with counts: today 10 fixed + 3 (`manual_stage_readings`) + 3
(`level_corrections`) + 4 (`reference_daily_discharge`) + 6 (gauge-link guards,
conditional on `to_regprocedure('public.operator_guard_gauge_zero_point_row()')`).
The M2-write migration therefore specifies:
- exact new predicate text, for the 0104 `level_corrections` INSERT and UPDATE row triggers (`trg_level_corrections_operator_guard_insert` and `_update`) ONLY:
  `(SESSION_USER = ANY (ARRAY['sapphire_operator'::name,
  'sapphire_correction_writer'::name]))` as the catalog renders it (the exact
  string is copied from a test database, not written by hand);
- per-row expectations for each new trigger (function name and trigger-type
  oracle value); the two changed triggers keep the count unchanged (same
  triggers, new predicate text); any later writer-guarded trigger (for example the gauge-link M4 zero-point edits) adds its own conditional term to the
  count, keyed on its guard function like the gauge-link term; copy the exact
  predicate string from a test database;
- writer grants are issued inside a block gated on that check, like the
  operator's, so a drifted trigger leaves the writer with no grants;
- add the writer to every hard-coded role list in the bootstrap (REVOKE loops
  ~340, 359, 395, 413; input_lineage exposure ~429, 463, 486; SET-reachability
  and membership checks ~499, 531) and to the REVOKE-all baseline;
- tests (both files exist): extend `tests/integration/db/test_operator_grant_matrix.py` (writer
  matrix) and `tests/integration/db/test_role_bootstrap.py` (convergence,
  membership, lists).

*Writer's full grants (F3), nothing else:* SELECT on `stations` and `tenants`
(the tenant guard), INSERT on `audit_log` and USAGE on `audit_log_id_seq`,
SELECT on `manual_stage_readings` (for the
conflict check), INSERT and column-scoped UPDATE (`valid_to` and end fields
only) plus SELECT on `level_corrections`. A grant-matrix test asserts the exact
set.

*Tenant and grants (F6).* The database trigger enforces tenant `chwrr` only.
Per-station grants (`human_station_grants`) are application-level: the route
checks them, the database does not. Multi-tenant writes are unsupported in
Stage 2 (a station of another tenant is refused by the trigger).

*Attribution (F7).* Until sign-in clears, the person recorded
(`requested_by`) is asserted by the application layer from
the principal, not proven by a login. The audit row says so. Interim path: the
operator CLI writes (as today, handle in audit detail).

*Pool settings (F8).* The writer pool sets its own `statement_timeout` (5 s) and
`lock_timeout` (2 s): the insert trigger takes a station-keyed advisory lock, so
a stuck holder must fail the request, not hang it.

*Capability code.* Today `HumanPermission` has `REVIEW = "review"` and `PUBLISH = "publish"` (`types/human_auth.py`); the CHECK `ck_human_station_grants_permission` allows `('review','publish')` and the 0062 deferred constraint trigger `human_publish_requires_review` (function `check_human_publish_grant`) enforces only that a `publish` grant requires a `review` grant (23514), plus owner/station immutability; it does not whitelist values (the CHECK does). Add `CORRECT = "correct"`. In one migration: the CHECK becomes `('review','publish','correct')` and the same migration replaces `check_human_publish_grant` and `human_publish_requires_review` so BOTH `publish` and `correct` require `review`, keeping the owner/station-immutable rule and still firing on review-grant deletion; the grant CLI (`choices` come from the enum) accepts it with no further change. `HumanPrincipal.allows(station, CORRECT)` is true iff the person holds the station's `review` grant and a `correct` grant (same rule shape as `publish`: review is the base). Bundles are grant sets, not code names: Hydrologist = review + correct; Lead = Hydrologist + publish (+ Manage, not a station grant); Administrator separate. Existing grants are kept; no automatic backfill and publishers are not auto-mapped: an operator adds `correct` grants with the CLI per hydrologist and station (MVP). Migration tests: existing grants survive; a `correct` grant without `review` is refused; deleting `review` while a `correct` (or `publish`) grant exists is refused at commit. Cascade: `PgHumanIdentityStore.revoke(REVIEW)` currently deletes only the station's `publish` grant and `cli/hydrologists.py` audits `also_revoked_publish`; it must also delete `correct`, and the audit detail must say so (for example `also_revoked_correct`), with a test.

*Guard predicate per row.* The `operator_guard_ok` VALUES list gets a
per-row predicate column. Exactly two existing triggers change to the
operator-or-writer predicate: the 0104 `level_corrections` INSERT and UPDATE
guards (the writer's grants are INSERT and end-only UPDATE on that table plus
`audit_log`). The `level_corrections` TRUNCATE guard, all 0103 and 0105
triggers and all older triggers keep the operator-only predicate (the writer has no grant on them). The guard functions' error messages say
"operator"; the M2-write migration rewords them ("operator or correction writer").

*Exit gate (protected change).* M2-write adds a LOGIN role, grants and guard-predicate changes that `operator_guard_ok` depends on: it needs independent Claude AND Codex patch reviews and owner PR approval, plus the full suite and integration tests on the real PostGIS container.

*Plumbing like the operator role.* `docker/bootstrap-roles.sh`, a password
variable and secret-file env var (used only when the enable flag is set), the opt-in compose overlay `docker-compose.correction-writer.yml`, `tests/unit/deploy/
test_compose_*`, `docs/standards/cicd.md` and `docs/standards/security.md`,
and the first-block session-termination logic of the bootstrap (rows ~45-200).

*Writer login off by default (the single rule; sign-in plan R5, 2026-12-14).* The convergence block creates `sapphire_correction_writer` `NOLOGIN` with no password unless an explicit bootstrap enable flag is set (the flag sets LOGIN and the password). Do NOT copy the operator's always-on password block. The secret is mounted only by the opt-in overlay `docker-compose.correction-writer.yml` (mirroring `docker-compose.operator.yml` and `docker-compose.dq-board.yml`), never by the base `api` service. With the writer NOLOGIN there is no pool and the write routes return 404; there is no separate application switch. Exit tests: grant-matrix test "login disabled by default", and a write-route matrix test (every write route requires a signed-in person plus the station grant). See `2026-12-09-local-human-sign-in.md` R5.

*Digest verification gap.* The writer cannot SELECT `observations`, so the
digest is recomputed on the API role's connection in a separate transaction.
The gap: inputs may change between that read and the write. Accepted for the
MVP (the add records its own digest and fit period, and a later diagnosis
shows any drift); closing it would need a writer read grant on observations,
which we do not give.

*Preview digest (F4).* SHA-256 over canonical JSON of: station, method,
parameters, checked range, `valid_from`/`valid_to`, the fit window, ids and
versions of every rating curve used, the reference-delivery ids, and the actual
sorted `(timestamp, value, qc_status)` pairs of the automatic and manual readings
that fall inside the fit window and checked range (hashed in a streaming
fashion). It does NOT hash the whole live-ingest overlap, so new readings after
the fit window do not invalidate a preview.

*Other rules.* `stacks_on_proof_offset`: the API role cannot read the feed
offset, so a write is refused ("offset unknown") unless the station is recorded
as same-zero or the request carries the required field `acknowledge_offset_zero` set true; real enforcement moves to M6a. That field is accepted only from a principal with the Correct-data capability (403 otherwise), is recorded in the audit row, and when set the route calls `check_stacks_on_proof_offset(record, 0.0, True)`; without it and without a same-zero record the route calls it with an unresolved offset and refuses. Acceptance: refused without the field on a station not recorded same-zero; accepted with it; a caller lacking Correct data cannot set it; the audit row shows it.
An end in the past is rejected before M6 (a correction has no effect yet); where an end date is given (always for `linear_time`, optional for the other methods) it must be after `valid_from`; the boundary rule is M6d.

Acceptance tests (M2-write).
1. A person without Correct data gets 403 on writes; writes are 404 when the writer login is disabled (default). R5: login disabled by default; write-route matrix (signed-in person plus station grant on every write route).
2. Connecting as the writer LOGIN role (not via SET ROLE): a station of another
   tenant is refused by the trigger; an overlapping add is refused; a direct
   UPDATE of parameters fails; end is the only update. Route-level: a person with Correct data and
   a grant on station A is refused on station B by the application check.
3. Stale or mismatched digest refused, including identical parameters with a
   changed value or qc_status inside the fit window (unchanged count and max
   timestamp); new readings after the fit window do not change the digest.
4. Change = end plus add is atomic (forced failure leaves the old record open).
5. Each write has an audit row with the principal and mandatory reason, marked
   application-asserted.
6. Contract file regenerated and test passes; migration up and down on a dump
   copy; existing human grants survive the capability CHECK rewrite, the 0062
   trigger change and the `HumanPermission` change (migration tests for each);
   `operator_guard_ok` passes with the new predicate and counts and a tampered
   trigger removes the writer grants; grant matrix and role bootstrap tests pass.
7. A stuck advisory lock held by a SECOND session fails the writer at
   `lock_timeout` (needs two connections in the test).

*Implementer notes (M2-write, built on branch `feat/level-correction-m2-write`; not part of the READY text).*
Migration is `0112_correction_writer_and_correct_grant`. Routes (all matrix class HUMAN, 403 without the `correct`
grant, 404 for station of another tenant): `POST .../records/preview` (returns the digest; works without the writer),
`POST .../records` (add), `POST .../records/{id}/end`, `POST .../records/{id}/change` (end plus add, one writer
transaction). The M-T2 `linear_time` shape is the `method` of the same add/change body (`offset_end_m`; the
dataclass refuses a missing end date and `offset_end_m` on other methods; the store refuses an early end). Choices the
plan left open: (1) `preview_digest` is required on add and change for both bases (a surveyed record hashes its
proposal only); (2) the past-end rule applies to the `end` route, not to a `valid_to` given on add or change (a
time-linear record is usually for a past period); (3) the feed-offset rule uses the confirmed offset of the gauge link
when one exists (then the record's own `stacks_on_proof_offset` must acknowledge a non-zero one) and otherwise
`acknowledge_offset_zero`; (4) the bootstrap guard check takes the WHEN text per row from two psql variables rather
than hard-coded literals. Not done here: M6b/M6c/M6d, the GET routes for humans (they stay reviewer-token), the
screen. The writer-pool sessions of `init` are ended on every bootstrap, so an API restart (or the pool's
`pool_pre_ping`) reconnects after a deploy.

### M2c: offset limit and rating-table pairing (after M2-write; READY, in `ready_scope`)

Owner decisions 2026-12-15: (1) real stations need offsets of -1.25 m, -3.1 m and -1.0 m, so the offset limit rises; (2) every correction records the rating table it was derived against, and is flagged for review when a newer table is stored. Nothing else: exclusions and flags are the data-quality "mark" level and are NOT part of M2c. Minimal and proportionate; no automatic carry-over, re-derivation or removal.

**1. Offset limit.** (The apply clamp that this text keeps at 1 m is superseded by M2d, migration 0114: it is 4 m.) Allow `|offset|` and `|offset_end|` up to 4.0 m (new constant; `MAX_OFFSET_M = 4.0`). Slope bounds stay (`MAX_SLOPE = 0.2`, `slope > -1`). `MAX_RESIDUAL_M` (1.0 m, clamps the drift/residual shown by the diagnosis, `types/level_correction.py:34,84,95,476`) is a separate diagnostic clamp, not the record limit: it must stay 1.0 for the suggestion's "is it stable" tests unless the diagnosis is shown to mis-clamp a 3 m offset (acceptance test below); do not change it without that evidence.
Places (verified on main e44d7c3c4, same code as 754a9aa98):
- `src/sapphire_flow/types/level_correction.py:32` (`MAX_OFFSET_M`); used at `:165-168` and `:311-314` (the two `__post_init__` checks, messages interpolate the constant) and in `services/level_correction_diagnosis.py:24,252-253` (the proposal gate "|offset| exceeds ..."). Decision: the suggestion keeps its own cap at 1.0 m through a separate constant `MAX_SUGGESTED_OFFSET_M = 1.0` used at `services/level_correction_diagnosis.py:252-253`; the record limit (`MAX_OFFSET_M`, 4.0) applies only to hand-entered and stored records. The suggestion never proposes a metre-scale offset (more likely a datum problem than drift).
- DB CHECK: `ck_level_corrections_bounds` hard-codes `1.0` in `db/metadata.py:4152-4154`. The CURRENT expression is the one 0110 created (`alembic/versions/0110_level_correction_time_linear.py:402-405`, with the `offset_end_m` clause), NOT the 0104 one. The new migration drops and recreates the constraint from that 0110 expression with `4.0` in both places; the downgrade restores the 0110 expression (`abs(offset_m) <= 1.0 AND abs(slope) <= 0.2 AND slope > -1 AND (offset_end_m IS NULL OR abs(offset_end_m) <= 1.0)`). Widening cannot violate existing rows; the downgrade refuses (clear error) while any row has `|offset_m|` or `|offset_end_m|` above 1.0.
- SECURITY DEFINER evidence validator: `public.level_correction_validate(jsonb,text,uuid,timestamptz,jsonb,uuid)` also hard-codes the limit: `(lc->>'offset_m')::float8 BETWEEN -1 AND 1` (0110:109) and `abs((lc->>'offset_end_m')::float8)<=1` (0110:126); the 0110 downgrade body repeats the first at :251, and the superseded 0108 body at `0108_level_correction_evidence.py:104`. The guard triggers on observation and history writes call it (0108), so without this change a corrected value with `|offset| > 1 m` would be refused when it is applied or archived. The M2c migration therefore does `CREATE OR REPLACE FUNCTION public.level_correction_validate(...)` with the current (0110 upgrade) body, changing only those two limits to 4 (`BETWEEN -4 AND 4`, `<=4`), same signature, owner and `search_path`. `CREATE OR REPLACE` keeps the existing grants (`docker/bootstrap-roles.sql:757-760`: REVOKE from PUBLIC, EXECUTE to `sapphire_worker`), which stay unchanged; the migration asserts them. The downgrade restores the 0110 upgrade body (limit 1) and refuses under the same condition as the CHECK. The implementer greps `alembic/versions` and `src` for any other offset limit of this kind and lists what was found in the PR.
- Preview warning: there is NO offset warning today (I found no 0.5 rule; `MIN_SPAN_LINEAR_M = 0.5` in `services/level_correction_diagnosis.py:41` is an unrelated linear-span rule, do not touch). Add one: when `|offset|` (or `|offset_end|`) is above 1.0 m, the diagnosis response lists a plain-language caution in `LevelCorrectionDiagnosis.assumptions` (`api/level_correction_diagnosis.py:231-232`; the field the screen already shows), e.g. "A shift of this size usually means a different gauge zero or a datum change, not sensor drift: check with the surveyor." Warning only; it does not block the add. Threshold constant `WARN_OFFSET_M = 1.0`.
- Tests that pin 1.0: `tests/unit/types/test_level_correction.py` (bounds cases), `tests/unit/services/test_level_correction_diagnosis.py`, `tests/unit/services/test_level_correction_suggestion.py`, `tests/integration/db/test_level_correction_store.py`, `tests/integration/db/test_level_correction_write_api.py`; update to the new limit and add the cases below.

**2. Rating-table pairing.** New nullable column `level_corrections.rating_curve_id UUID`, composite FK `(rating_curve_id, station_id)` to `rating_curves (id, station_id)` (the unique `uq_rating_curves_id_station` already exists, `db/metadata.py:753`; this prevents pairing another station's table). Nullable so the existing rows stay valid (they show "not recorded"). No snapshot of valid_from/valid_to: they are read through the id (a curve's `valid_to` is set later when superseded, so a snapshot would go stale); the list and preview show `rating_curve_id`, `version`, `valid_from`, `valid_to`.
- Which table is recorded ("the station's active curve", defined once): `DiagnosisReader.curves(station_id)` (`api/level_correction_diagnosis.py:452`), i.e. `PgRatingCurveStore.fetch_all_curves_for_station` without dated-only tables, ordered by `(valid_from, version)` ascending (`store/rating_curve_store.py:45-58`). The active curve is the LAST element of that list (latest `valid_from`, then highest `version`). The same set and order are used for the preview digest (`api/level_correction_digest.py:27`, so a table stored between preview and save already refuses the save), for the pairing and for `rating_review_needed`. A station with no table in that set records NULL. Dated-only tables are neither paired nor counted as "newer".
- Where the read happens and how the id enters the record: the write routes have three callers of `_record_from` (`api/routes/api_level_correction_write.py:288` preview, `:307` add, `:387` change). `_record_from` builds a frozen `LevelCorrection` from the body (the body does not carry the id). In add and change, right after `_verified(conn, record, body)` and before `store.add`, a helper `_paired(conn, record)` reads the curves on the API connection (`conn`, from `get_connection`; the writer login has no SELECT on `rating_curves` and gets none) and returns `dataclasses.replace(record, rating_curve_id=<active id or None>)`; the writer transaction then adds that record. This is required because `PgLevelCorrectionStore.add` copies only attributes the record already has (`store/level_correction_store.py:99-103`). The preview route stores nothing; its response (`PreviewDigest`, `extra='forbid'`) gains the intended pairing (id, version, valid_from, valid_to).
- Not locked after insert: the writer's UPDATE grant is only `(valid_to, ended_by, ended_at, end_reason)`, so the pairing is immutable like the other evidence fields.
- "Review needed": computed on read, not stored. `newer_table_stored` when the curves set above contains a table ordered after the paired one by `(valid_from, version)`; `current` otherwise; `not_recorded` when the pairing is NULL. Add `rating_curve_id`, `rating_version`, `rating_valid_from`, `rating_valid_to`, `rating_review_needed` (a `Literal` string `current | newer_table_stored | not_recorded`, not a bare bool) to `LevelCorrectionRecord` (`api/level_correction_records.py:15-45`, `extra='forbid'`, so they must be added to the model). A flag only: a person decides; nothing is changed, ended or re-derived.
- All five routes produce the fields the same way: `to_record(record)` (`api/level_correction_records.py:52`) is the shared mapper for list, single, add, end and change, and `ChangeResult` embeds the same `LevelCorrectionRecord` twice (`api/level_correction_write.py:91-94`, `ended` and `created`). `to_record` gains a second argument, the curves list from `DiagnosisReader(conn).curves(station_id)` read on the API connection (every one of these routes already has `conn`); add, end and change read it after the writer transaction commits, so the returned flag reflects the stored tables.
- Domain type: `LevelCorrection` (`types/level_correction.py:125`) gains `rating_curve_id: RatingCurveId | None = None`; `store/level_correction_store.py` `_record` (`:30-58`) maps it; `add` (`:82-106`) builds its INSERT from the table's own columns, so no further edit there. The `/level-correction` write body (`api/level_correction_write.py:25-66`) does NOT gain the field (server-set).
- Evidence/seam note: `rating_curve_id` is NOT part of the 12-field `linear_time` evidence record or the M6a evidence digest. M2c does change one thing in the live apply path: the evidence validator's offset limit (Section 1), which is what lets a corrected value with `|offset| > 1 m` be applied at all.
- Regenerate `docs/api/level-correction-openapi.json` (drift-tested by `tests/unit/api/test_level_correction_contract.py`).

**Migration.** Next free after head `0112`: `0113` (confirm at merge). One migration: replace `ck_level_corrections_bounds` (4.0, from the 0110 expression), `CREATE OR REPLACE` `level_correction_validate` (4), `ADD COLUMN rating_curve_id UUID NULL`, add the composite FK `ON DELETE NO ACTION` (deleting a rating table that a correction references is refused; the operator holds DELETE on `rating_curves`, `docker/bootstrap-roles.sql:1248`, so the operator must end or re-pair first; corrected by M2d item 5: there is no re-pair). Live-database migration on a protected input table: dump-copy up and down rehearsal required (as for 0112). Downgrade drops the FK and column, restores the 0110 CHECK and validator body (limit 1.0), and refuses while a row exceeds 1.0.

**Grants impact (verified).** None needed. `docker/bootstrap-roles.sql` gives the writer `GRANT SELECT, INSERT ON public.level_corrections` (table-level, `:1380-1381`) and the operator the same (`:1270`); a new column is covered automatically. UPDATE stays column-restricted to `(valid_to, ended_by, ended_at, end_reason)` (`:1272`, `:1383`), so the new column is unwritable after insert. The FK check runs as the table owner, so the writer needs no grant on `rating_curves`. `sapphire_api` has `SELECT` on the table (`:1414`) and reads the curves already. The grant-matrix tests (`tests/integration/db/test_operator_grant_matrix.py:165-180`, `tests/integration/db/test_correction_writer_role.py:231-238`) pin table and column UPDATE grants, not an INSERT column list: they must pass unchanged, and one assertion is added that the writer cannot UPDATE `rating_curve_id`.

**Guard impact (verified).** The operator_guard row functions and triggers do not enumerate the changed columns, but the SECURITY DEFINER `level_correction_validate` (called by the observation/history guard triggers) hard-codes the offset limit and IS changed (Section 1). The row guard `operator_guard_level_correction_row()` (0104, replaced in 0112) checks only `station_id` unchanged, `valid_to`/`ended_at` on UPDATE, no ended INSERT, and READ COMMITTED + overlap on INSERT. `tests/unit/db/test_operator_guard_migration.py:79` iterates table names only. The trigger WHEN predicate and `bootstrap-roles.sql:1148-1193` trigger text are untouched. The `ck_level_corrections_bounds` replacement is a CHECK; the validator replacement is a guard-path function change.

**Protected?** YES. The migration replaces a SECURITY DEFINER function (`level_correction_validate`) that the capture/history guard triggers call, and loosens a safety limit on a protected input table (`level_corrections` is in `_PROTECTED_INPUT_TABLES`, `api/routes/tables.py:48`). Required: independent Claude AND Codex patch reviews plus owner PR approval (as for M2-write and M6a). Grants and roles are unchanged.

**Acceptance tests.**
1. `LevelCorrection` accepts offset -3.1, -1.25, 1.0, 4.0 and `offset_end_m` -3.1; rejects 4.01 and -4.01 (type and DB CHECK both, via the same inputs); slope 0.21 still rejected.
2. A writer-role INSERT of offset -3.1 succeeds; of 4.5 fails on `ck_level_corrections_bounds`.
3. Preview of offset -3.1 returns the caution in `assumptions`; offset 0.9 and exactly 1.0 return none; an add above 1.0 still succeeds.
4. Diagnosis `MAX_RESIDUAL_M` still clamps at 1.0 for a record with offset -3.1 and the "is it stable" outputs of an existing fixture are unchanged (pin current values).
5. An add records the active curve id; a station with no curve records NULL; a client-sent `rating_curve_id` is ignored/rejected; a table stored after the preview refuses the save (existing digest behaviour, one regression test).
6. List and one-record routes return the pairing fields; `rating_review_needed` is `current` when no newer table exists, `newer_table_stored` after a later `valid_from` or higher version is stored, `not_recorded` for a NULL row; nothing is modified by the flag.
7. FK refuses pairing a curve of another station; the writer cannot UPDATE `rating_curve_id`.
8. The evidence validator accepts a `constant` record with offset -3.1 and a `linear_time` record with `offset_end_m` -3.1, and still rejects 4.01; EXECUTE grants on `level_correction_validate` are unchanged after the migration; a corrected value with offset -3.1 passes the capture/history guard triggers.
9. The suggestion still never proposes `|offset| > 1.0` (`MAX_SUGGESTED_OFFSET_M`).
10. Add, end and change responses (both records of a change) carry the pairing fields and the flag; deleting a `rating_curves` row referenced by a correction is refused (`NO ACTION`).
11. Migration 0113 up/down on a dump copy: pre-existing rows remain valid with NULL pairing; downgrade refuses while a row exceeds 1.0; contract file regenerated and drift test green.

**Risks.**
1. A metre-scale offset is more likely a datum problem than drift: the suggestion keeps its 1.0 m cap (decided above) and the preview shows the caution above 1.0 m.
2. A 3 m offset applied to a level feeds the rating: a wrong large offset shifts discharge strongly. Mitigated by M6a/M6b being inactive until per-station activation, the preview effect table, and the caution.
3. The "newer table" test uses `valid_from`/version ordering; backfilled older tables stored later are not flagged (acceptable: only a table that is newer in validity matters).
4. Existing rows show "not recorded"; no backfill (the table they were derived against is unknown).

**Docs to update with the change.** `docs/spec/database-schema.md` (~:1757, the `|offset_m| <= 1.0` CHECK text, plus the new column and FK), `docs/spec/api-v1-review.md` (~:904, the "|offset| 1.0 m" bounds line, plus the new record fields and the preview caution), `docs/plans/2026-12-09-level-correction-alignment.md` (~:246, the `MAX_RESIDUAL_M` clamp note: record limit now 4 m, clamp unchanged), and the regenerated `docs/api/level-correction-openapi.json`.

**Open owner questions.**
- Owner decision 2026-12-15: alerts stay on the raw sensor level until CHWRR confirms which reference (sensor scale or manual gauge) the warning and danger thresholds use. The question goes to CHWRR on 2026-12-18. No correction changes any alert comparison before then; a later change needs its own plan. M2c does not touch alert code.
- No other open owner questions.

### M2d: apply limit and M2c review fixes (after M2c; READY, in `ready_scope`)

Status: DRAFT. Not in `ready_scope`; the orchestrator adds it after one independent review. No agent implements it before that. **Protected change** (replaces a SQL function the capture and history guards call, touches a migration and the validator's neighbours): independent Claude AND Codex patch reviews and owner PR approval. Migration: next free after 0113, `0114` (confirm at merge).

Why. M2c raised the record limit to 4 m but left the apply clamp at 1 m, so a stored 3.1 m correction is applied as 1.0 m. Owner direction 2026-12-15: corrections above 1 m must really apply. Two independent reviews of the merged M2c (commit 2c437460f, PR #812) also found real defects, folded here after each was re-read in code. The suggestion cap (`MAX_SUGGESTED_OFFSET_M` = 1.0) and the station feed limit (`feed_offset_m` <= 1.0) do not change.

**1. Apply clamp 1 m to 4 m (`MAX_OFFSET_M`).** Verified at: `types/level_correction.py:39` (`MAX_RESIDUAL_M = 1.0`), `:89` and `:100` (residual and drift clamp), `:483` (inverse-search window `corrected_m +- MAX_RESIDUAL_M`); SQL `alembic/versions/0110_level_correction_time_linear.py:170` (`linear_time` branch) and `:197` (constant/linear branch) hard-code `greatest(-1, least(1, ...))`.
- Python: `MAX_RESIDUAL_M = MAX_OFFSET_M` (one constant, no second number). The inverse bisection window follows it; it stays valid because the residual is within +-4 and slope > -1 keeps the corrected value strictly increasing. Slope times a large stage distance can still exceed 4 m; the clamp at 4 m remains the safety net.
- SQL: migration 0114 `CREATE OR REPLACE FUNCTION public.level_correction_apply(float8, jsonb, timestamptz)` with the 0110 body and `-4`/`4`. Same signature, owner, `LANGUAGE sql STABLE PARALLEL SAFE`, `search_path`; `CREATE OR REPLACE` keeps the ACL. Do not copy the 0113 grant assertion (see item 2): 0114 runs `REVOKE ALL ... FROM PUBLIC` and `GRANT EXECUTE ... TO sapphire_worker` (guarded by `pg_roles`, as 0110 `_GRANTS`) so it converges on any ACL state. The two-argument function was dropped in 0110 (`DROP FUNCTION level_correction_apply(float8, jsonb)` in upgrade); verified nothing else creates it, so there is nothing else to change.
- Callers: in SQL only the 0110-patched `forecast_rating_input_history(uuid)` and the capture guard `provisional_discharge_insert()` call the function (by the three-argument name, so the replace reaches them). The Python modules (`services/level_correction_apply.py` `correct_frame_level`, `provisional_discharge.py`, `rating_derived.py`, `station_rating.py`, `api_level_correction_write.py`) use the Python seam, governed by `MAX_RESIDUAL_M`. Migration tests for 0110/0113 that seed offsets above 1 m must target their own revision, not head, or 0114's downgrade refusal breaks them. Exit check: grep every `level_correction_apply` and `MAX_RESIDUAL_M` use and list each in the PR.
- Already-captured evidence: correction capture is not activated (M6b), so none is expected, but the history reader recomputes from stored evidence and would change a value silently. The migration refuses (and says so) if any `rating_derived_discharge` / `provisional_discharges` row carries `level_correction` with `abs(offset_m)` or `abs(offset_end_m)` above 1, as 0110 does for lineage.
- Downgrade: restore the 0110 body (clamp 1; 0113 never touched `level_correction_apply`). Parameterise the limit in ONE function-body template (upgrade 4, downgrade 1), not two copies. Refuse only while captured evidence (`rating_derived_discharge.content`, `provisional_discharges.content`) has an offset above 1 m (see item 4). Live `level_corrections` rows above 1 m are valid at the 0113 state and must NOT block the 0114 downgrade (0113's own downgrade refuses on them).
- Parity tests (SQL vs Python, same inputs, tolerance 1e-9): constant, linear (with slope), `linear_time` at start, middle, end of its period; offsets -4, -3.1, -1.25, 1, 3.1, 4; a slope case that exceeds 4 (clamped to 4); the unchanged NULL refusals. Plus a positive and a negative **-3.1 m round trip**: capture (guard accepts, evidence frozen) then `forecast_rating_input_history` returns the level shifted by 3.1, not 1.0, and the Python inverse of the corrected level returns the frame stage.
- Flip the tests that pin the clamp: `tests/unit/types/test_level_correction.py:115` (`test_the_residual_is_clamped`: offset 1.0 + slope 0.2 * 50 = 11 now clamps to 4.0, so the expected value becomes 54.0), `:174` (-3.1 now gives -3.1), `:285` (`test_the_clamp_is_a_safety_net` expects 4.0), `:131` round trip through the clamp (new numbers); `tests/integration/store/test_level_correction_time_linear.py:381` (`test_the_clamp_holds_in_sql`: offsets 50 now give +4.0, `0.5 + 4.0`). Verify each flipped number by running it.
- Docs to correct (all say the clamp stays at 1 m or the record may exceed it): `docs/touchpoint-maps.md` ~3420 and ~3481 (also `offset_end_m` within +-1 becomes +-4), `docs/spec/database-schema.md` ~1776, ~1784, ~1790 (+-1 becomes +-4), `docs/spec/api-v1-review.md` ~871-872 (remove "still clamped at 1 m") and ~913 (clarify: suggestion 1.0 m; record up to 4.0 m, applied in full), `docs/plans/2026-12-09-level-correction-alignment.md` ~72-75 and ~245-247, `docs/spec/types-and-protocols.md` ~7300 (`clamp(..., -1, +1)` becomes +-4), `docs/plans/2026-12-12-level-correction-time-linear.md` ~25, ~93-97, ~149, ~159, and this plan (M2c text at ~50 and ~370 stays as the record, with a one-line "superseded by M2d" note, not a rewrite). `docs/standards/security.md` ~1525 gains one line for 0114. `services/level_correction_diagnosis.py:371` (the "exceeds MAX_SUGGESTED_OFFSET_M" note) is about the suggestion cap, which does not change: **rejected, correct as is**.
- Preview caution: `OFFSET_CAUTION` (`level_correction_diagnosis.py:252`) is true today but silent on application. Append: "The full shift is applied to the water level." (keep it non-blocking; the 1.0 m `WARN_OFFSET_M` threshold stays). Update the caution text in `api-v1-review.md` ~870 and the contract test.

**2. Restore path: 0113 rejects default PUBLIC EXECUTE (Codex 1, High, verified real).** `0113_*.py` `_ASSERT_GRANTS` raises when `has_function_privilege('public', validator, 'EXECUTE')`. A dump restored with `--no-acl` (the documented path, `docs/standards/cicd.md` ~2056) leaves the default ACL (PUBLIC EXECUTE) on every function, and `docker-compose.yml` `init` runs `alembic upgrade head` (:421) BEFORE `docker/bootstrap-roles.sh` (:423), which is what re-narrows the validator and apply function (`bootstrap-roles.sql` ~751-762). So an 0112 dump restored with `--no-acl` fails at 0113 and `init` stops before the repair. A dump already at 0113 is not affected (no migration runs). 0113 is merged and cannot be edited, and 0114 cannot run before it, so:
- Scope: only dumps at schema 0110-0112 restored with `--no-acl` are affected (0108/0109 do not have the 3-argument apply function in the same state, and a 0113 dump needs no migration). `init` alone cannot recover: it runs `alembic upgrade head`, then `provision_tenants`, then `bootstrap-roles.sh` (`docker-compose.yml:419-424`), so 0113's assertion aborts first.
- Runbook (`docs/standards/cicd.md` restore step 3), primary fix: after `pg_restore` and BEFORE `docker compose run --rm init`, run as the database owner `REVOKE ALL ON FUNCTION public.level_correction_apply(float8,jsonb,timestamptz), public.level_correction_validate(jsonb,text,uuid,timestamptz,jsonb,uuid) FROM PUBLIC;` (signatures as in `bootstrap-roles.sql` ~755-757). The worker grant is restored by the normal bootstrap that follows. Running `bootstrap-roles.sh` first is NOT verified (it needs the secret files and roles) and is not the documented path.
- 0114 does not assert; it converges (item 1). Any later migration that wants an ACL assertion must repair first (revoke, grant, then assert).
- Rehearsal test (`tests/integration/db`): at 0112 `GRANT EXECUTE ... TO PUBLIC` on the validator and apply function (the `--no-acl` state); `upgrade` to 0113 fails with the PUBLIC message (documents the trap); run the REVOKE above, `upgrade` reaches 0114 and the function ACL is narrow. Also a dump-copy rehearsal of 0112 to 0114 and back on a scratch container.

**3. Race: digest, pairing and list read curves separately (Codex 2, verified real).** `_digest_of` -> `preview_digest` reads curves (`level_correction_digest.py:27`), `_paired` reads them again (`api_level_correction_write.py:174-178`), both in separate statements on a READ COMMITTED connection, and the list route reads curves (`api_level_correction.py:129`) before the records (`:133`). A table stored between the digest and the pairing is paired although the reviewer never saw it; a table deleted in that window makes the writer's INSERT fail the FK with SQLSTATE 23503, which `_write` does not map (it would surface as a 500).
- One curve read per request, in all three routes: read the list once (`DiagnosisReader(conn).curves(sid)`), pass it to `preview_digest` (new parameter, no second read inside) and to `_paired` (take the list, not the connection), and to `to_record`. The preview route (`preview_level_correction`, ~303-305) reads twice today (digest, then pairing fields) and uses the same list; in `change_level_correction` the same list serves `_verified` and `_paired`.
- Compare before write: unchanged, the digest contains `(id, version)` of the curves, so pairing from the same list cannot differ from what was previewed.
- Map SQLSTATE 23503 on the correction insert to 409 "The rating table changed; preview again." in `_write` (only for `fk_level_corrections_rating_curve`; any other 23503 still propagates).
- List route: read the records first, then the curves, so a table stored in between can only add a "newer table stored" flag, never hide one. (The reverse order could show `current` for a table already superseded.)
- Tests: (a) unit, a fake reader whose `curves` returns different lists on its first and second call: the digest and the pairing must use the first list only (fails on today's code because `_paired` reads again); (b) the 23503 mapping, via a forced FK failure on the correction insert (for example a fake writer action raising an `IntegrityError` whose `diag.constraint_name` is `fk_level_corrections_rating_curve`, and a second with another constraint that must still propagate): 409 for the first. A real delete between preview and add cannot reach it (the digest changes, so the 409 stale-preview comes first, which is also worth one test); (c) within a single request, a table stored after the curve list is read: the pairing is a table from that list, never a later one.

**4. Downgrade of 0113 only checks live rows (Codex 3, verified real).** The 0113 downgrade tests `level_corrections` only (right for the table CHECK), but the restored 1 m validator also revalidates captured evidence: `0110:489` restores the 1 m validator body and `0108:192-196` calls it from the capture guard and the history reader (`PERFORM level_correction_validate(...)`). Evidence rows with offset above 1 m (possible since 0113, and with M2d applied above 1 m) would then make `forecast_rating_input_history` raise on read. 0114's downgrade (and a follow-up note for 0113's own downgrade) refuses while `rating_derived_discharge` or `provisional_discharges` hold `content->'level_correction'` with `abs(offset_m) > 1` or `abs(offset_end_m) > 1`, mirroring the lineage check in the 0110 downgrade. 0113 itself cannot be edited; the downgrade test goes in 0114's migration test, and the runbook says "downgrade 0114 first".

**5. Runbook corrections (Codex 5 / Claude 4, verified real).** `store/rating_curve_store.py:146-160`: a DHM re-import first deletes the delivery's curves; when any `level_corrections` row references one, the FK (NO ACTION) raises `DeliveryCurveDependencyError` ("resolve reference before retrying"). The ended record still holds the FK, and the pairing column is immutable (the writer has no UPDATE on it), so ending a record does not release the table. The M2c plan text at ~343 ("the operator must end or re-pair first") is wrong: there is no re-pair. State in this plan, `docs/spec/database-schema.md` and the operator runbook: once any correction (open or ended) is paired to a table, that table's delivery cannot be replaced by re-import; the recovery is a new delivery that adds a table (a new version) rather than replacing, or an operator-only manual removal of the correction rows by a reviewed migration. Any real re-import need is escalated to the owner; MVP: document, do not build.

**6. Tests the reviews found missing (Codex 6 / Claude 3, 4).**
- A dated-only curve is ignored by pairing and by the review flag (`fetch_all_curves_for_station` excludes `dated_only` by default; `active_curve` doc says so, nothing pins it): a station with a dated-only table paired later than the normal one still pairs with the normal one, and the flag does not report `newer_table_stored` for it.
- Closed latest curve: `active_curve` takes the last `(valid_from, version)` table even when its `valid_to` is set (closed, no open table). Decision: pairing means "the station's most recently stored table", open or closed; the flag compares by the same order, so it stays consistent. Pin it with a test and one sentence in `api-v1-review.md`. (If the owner wants "pair only with an open table" instead, that is a separate change; not raised: no evidence of a station in that state.)
- The stale-preview race (item 3) as above.

**Exit.** Full unit suite plus the integration tests on the real PostGIS container; migration dump-copy rehearsal up and down (0112 to 0114 and back); `pyright` and `ruff`; every doc line above updated; regenerated `docs/api/level-correction-openapi.json` only if the preview caution text is in the schema example. PR text lists the grep of all apply callers.

**Findings checked and not kept.** The diagnosis note at `services/level_correction_diagnosis.py:371` (suggestion cap; correct). Nothing else rejected; all six review findings above held in code.

## M4a. Automatic suggestions (on demand, no table, advisory)

Sequenced AFTER M2-read, because it shares the contract file and the overlap
default. Route: `GET /api/v1/stations/{id}/level-correction/suggestion?from=&to=`
(REVIEW class, same tokens and scope as the diagnosis). With no `from`/`to` it
reuses the M2-read overlap default, including its 422 over the cap. Response:
`bucket` (below), `pooled` (offset, standard error, pair count), `windows` (list
with each offset, standard error, pair count, period), the proposed record fields
when a bucket proposes one, `pairs_missing` (how many more pairs are needed when short), `reason` text, and
the same `provisional` and
gap fields as the diagnosis (including `unchecked_inputs`, new in M2-read).
Nothing is stored. A person with Correct data can still add any correction by hand (M2-write); the
rule only informs.

Sub-windows: N = `SUBWINDOW_COUNT` windows of EQUAL TIME across the period, where
the period is the requested (or defaulted) `from`/`to`, not first-to-last pair
(so seasons are not mixed and the windows are predictable); a pair belongs to the
sub-window containing its MANUAL reading's timestamp; a sub-window with fewer than `MIN_PAIRS_PER_WINDOW`
pairs is reported as `insufficient` and excluded from the agreement check (if
fewer than 2 remain the bucket is `insufficient_data`). The offset is the
median difference per window (constant method); the linear candidate is
computed on the pooled window only, not per sub-window (too few pairs per
window), and uses the existing recommendation rule.

Named constants in one module (provisional, owner-tunable):
`SUBWINDOW_COUNT = 4`, `MIN_OFFSET_M = 0.001`, `MIN_PAIRS_PER_WINDOW = 10` (the constant method's
existing minimum), `AGREEMENT_SE_FACTOR = 2.0`, `NOISE_SE_FACTOR = 2.0`.
Standard error = 1.4826 * MAD / sqrt(n) with MAD from the repository `_mad`
(unscaled median absolute deviation, hence the 1.4826). The SE is optimistic:
readings from the same sensor are autocorrelated, so effective n is smaller
than the pair count; that is why the factors are 2, are advisory, and the
numbers are shown to the lead.

Bucket precedence (first match wins): `insufficient_data`;
`no_correction_justified` (absolute pooled offset not above `NOISE_SE_FACTOR`
times the pooled standard error; if the standard error is 0 because MAD is 0,
the offset is compared against a floor of `MIN_OFFSET_M = 0.001` m instead); `consistent_sign_unstable_size` (all window offsets share the
pooled sign but at least one lies beyond `AGREEMENT_SE_FACTOR` standard errors
of the pooled offset); `constant` (all within); `linear` only when `constant`
holds and the pooled linear candidate beats it under the existing 0.8x rule.
Only `constant` and `linear` propose record fields; `consistent_sign_unstable_size`,
`no_correction_justified` and `insufficient_data` propose none (a person with Correct data can still
add one by hand). Linear is evaluated only when `constant` holds, intentionally:
an unstable constant offset is not made believable by adding a slope.
Implementation notes (M4a): a sixth bucket `inconsistent_sign` (a window beyond the agreement band
that does not share the pooled sign) proposes nothing; the precedence list above leaves that case
unnamed. If the manual readings carry more than one `stage_reference`, the response lists them in
`inputs.manual_stage_references`, adds the gap `mixed_manual_datums` and proposes nothing. A period too
short to cut into `SUBWINDOW_COUNT` windows of at least one second is 422.
Which bucket stations 280 and 450 land in is computed offline on the pilot files
(local-only) before the constants are fixed; nothing here claims it. Auto-apply
is out of scope.

Acceptance tests (synthetic; each bucket hit by construction).
1. Stable offset -> `constant` with that value.
2. Same sign, magnitude varying beyond the band -> `consistent_sign_unstable_size`.
3. Offset within noise -> `no_correction_justified`; the band shrinks with more pairs.
4. Too few pairs -> `insufficient_data` with `pairs_missing` equal to the shortfall; a sparse
   sub-window is excluded, not zero-filled.
5. Linear only if the 0.8x rule and support hold; never past the bounds.
6. Response carries `provisional: true`, `automatic_by_qc_status` and the
   `unchecked_inputs` gap when RAW readings are present.
7. Database unchanged after a request; consumer and out-of-scope tokens get
   nothing; over-cap overlap returns 422.
8. Changing a named constant moves the bucket as expected.
8b. MAD = 0 (all pair differences equal): uses the `MIN_OFFSET_M` floor, no
   division by zero; a fixed offset above the floor gives `constant`.
9. Precedence: a case matching both `no_correction_justified` and a wide window
   spread resolves to `no_correction_justified`.
(The "hand-added correction accepted" check belongs to M2-write acceptance, not
here.)

## M5. Manual-gauge reading entry: superseded

Superseded by owner answer 8 (2026-12-11): manual readings enter by file import only; the importer (dry run by default, reports conflicts, supersede only when asked) is the workflow. No screen entry, no entries table. Owner answer 9: no single-reading fix.

## M6. Link into rating, training, forecast (HIGH RISK), split in four

### M6a. Evidence, guards, function changes, golden tests. No activation.

Scope (all as acceptance tests below, no pointer to another draft): capture
guard (`0080:285`, `0085:210`), replacement of `forecast_rating_input_history`
(0095) keeping SECURITY DEFINER, `search_path`, REVOKE/GRANT, frozen
fingerprinted evidence, the protected provisional writer, expired-curve gap
handling, offline conversion alignment, frozen inverse state.

*Seam with no activation.* Each corrected site function takes an explicit
optional `correction: LevelCorrection | None` argument (default None, meaning
"no record"). M6a wires the argument and tests with an explicit record; nothing
in the live paths passes one until M6b. Golden tests therefore compare
`correction=None` against pre-change output AND `correction=<record>` against
the hand-composed apply-then-rate result, so doing nothing cannot pass.

*Feed offset source for `stacks_on_proof_offset`.* The effective offset is the
`offset_m` of the rating-reference proof bound to the feed
(`types/rating_reference.py`, read through the same path as
`services/rating_derived.py`), or 0 for an owner-assumed same-zero reference.
M6a enforces `stacks_on_proof_offset` at activation time using that source
(not at write time, where the API role cannot read it). If that source cannot be
resolved for a station, activation is refused.

*Classifier for conversion sites.* A test walks `src/` with `ast` and flags ANY
use of `.convert(` or `.stages` on any expression (variable, attribute, or the
chain `RatingConverter.from_curve(curve).convert(level)`, as in
`provisional_discharge.py:127`), plus `RatingConverter.from_curve` and
`convert_provisional_level` calls, plus functions that take a
`RatingConverter` parameter (`api/forecast_peak_comparison.py:211`); the name set
includes `convert_level_to_discharge` (`rating_conversion.py:195`). Simplest
rule: key on the attribute names `convert` and `stages`; false positives are
allowlisted with a reason. Entries are keyed by (file, enclosing function),
not line, and recorded as corrected / exempt (reason) / preview-only. An
unlisted site or a vanished listed one fails. Starting list (re-verify at
implementation): corrected `services/rating_derived.py`,
`services/provisional_discharge.py`, `services/station_rating.py::derive_discharge`,
`api/forecast_peak_comparison.py` (inverse); exempt
`services/station_rating.py` (other functions), `store/rated_threshold_codec.py`,
`services/skill/rated_thresholds.py`, `api/rated_threshold_skills.py:81-82`
(`converter.stages` range only), `cli/import_dhm_delivery.py`,
`services/rating_delivery.py`; classify the wrappers in
`services/rating_conversion.py` and `services/level_correction_diagnosis.py`
(preview-only).

Acceptance tests.
1. Golden: `correction=None` gives identical output at every corrected site.
2. Seam: with an explicit record, each corrected site equals apply-then-rate.
3. Classifier test passes and fails on an injected unlisted site (including a
   chained `.convert`).
4. Expired curve: a level at a time after the curve's `valid_to` yields a
   reported gap, not a conversion with the stale curve; which curve-bound proof
   supplies the offset is asserted.
5. Protected provisional writer (`provisional_discharge_store.py:87`): DECIDED, it
   is corrected, like `provisional_discharge.py` (no exemption): the writer stores
   the corrected value and the correction lineage. Test: with a record the stored
   provisional row equals apply-then-rate and carries the record id; with
   `correction=None` the stored row is byte-identical to before.
6. Frozen inverse state: issuance freezes the record id and parameters in the
   capture evidence JSON under a new top-level key `level_correction`
   (`record_id`, `method`, parameters, `effective_offset_m`); no new table. This
   needs the M6a migration (first of M6a, number at merge) that updates the
   capture guard to accept that key (`0080:285`, `0085:210`) and the 0095 function
   to read it. Test: re-reading after the record is ended returns the same
   inverse, including at the peak-time validity boundary; the clamped residual is
   inverted explicitly (round trip at +-1 m).
7. Offline conversion (`station_rating.py` derive path) uses the same effective
   offset frame as the live path: same level in, same discharge out, test pair.
8. Capture guard: trigger insert accepts the new top-level lineage key and still
   rejects unknown keys under `source`.
9. 0095 replacement. What CHANGES: the function additionally reads the optional
   `level_correction` key from frozen evidence (absent = no correction, as 0)
   and includes it in the fingerprint it recomputes; what is PRESERVED: SECURITY
   DEFINER, `search_path`, REVOKE/GRANT. Tests: pre-M6a frozen row, both history readers, a correction
   crossing a table endpoint; downgrade restores the old function (and its
   SECURITY DEFINER/search_path/grants); up and down run on a dump copy.
10. `check_stacks_on_proof_offset(record, effective_offset_m | None,
    acknowledged) -> None` is a pure function (M6a has no activation route; M6b
    calls it): raises when the offset is non-zero and not acknowledged, or when it
    is `None` (unresolvable). Tested over those cases.
11. Evidence: with a record, frozen evidence carries the correction id and
    parameters and the fingerprint CHANGES; with `correction=None` the evidence
    and fingerprint are byte-identical to before.

*M6a implementation notes (decisions, 2026-12-10).* (1) Migration number: M6a landed as
`0108_level_correction_evidence`, so the M2-write grants migration is numbered 0112 or later, at merge (0109-0111 are taken). (2) Where the correction lineage lives: in the evidence JSON, not a column.
The protected provisional row's `content` text is hash-bound by its fingerprint and already carries all other
lineage, so the key `level_correction` goes there (and in `rating_derived_discharge.content`); no new column,
table, trigger or grant. (3) The peak inverse in `api/forecast_peak_comparison.py` does NOT read frozen evidence
today: it reads config bindings and the live reference. M6a adds the seam (`_convert_peak(correction=...)`, taking
the frozen record) and `frozen_correction_from_content`; M6b must route the frozen record from the issued
forecast's evidence to it. (4) Acceptance 4 is enforced inside the seam: with a record that covers the measurement instant, a rating
that is expired or not yet started at that instant is a gap at every site (`correct_frame_level` raises
`RatingGapError`; the native derive records the rejection `correction_rating_gap`, the offline derive counts
`skipped_gap`, the provisional conversion and its writer refuse). The standalone
`select_rating_for_corrected_level` also reports a missing curve or a proof bound to another curve as a gap and
takes the offset from the proof bound to the chosen curve. Without a record, expired-rating conversion is
unchanged. (5) The 0073 provisional insert trigger now range-checks the CORRECTED level, requires the key's
station, offset frame and a measurement before expiry (migration 0108), so the Python writer and the trigger agree.
(6) `check_stacks_on_proof_offset` uses only its `acknowledged` argument (the record's own flag is not consulted)
and requires a finite offset; M6b decides what it passes. (7) Correction: the 0095 reader recomputes no
fingerprint. The binding between the key and the stored row is the content hash (`fingerprint` = SHA-256 of the
whole content text, checked by the reader and by a table CHECK). Acceptance 9's wording "includes it in the
fingerprint it recomputes" means exactly that. (8) The key carries the record's `station_id` and a record for
another station is refused at every site and by the guard, reader and trigger. (9) `station_rating_history` (0085)
is not patched: it never reads the level; shape is enforced at insert and by the 0095 reader.
(10) ONE stored-row validation, `public.level_correction_validate(...)` (0108), is called by the capture guard, the
0095 reader (every sample, rejected or not) and the 0073 provisional trigger, so the three cannot disagree. It
refuses: other than exactly the 11 fields (also in the raw text: duplicate keys), numbers outside float8 or their
bounds, a non-zero slope below 1e-12, a pivot or range beyond 1e6 m, a linear record without pivot or checked range, validity not covering the
measurement instant, an embedded rating that is expired or not yet started at that instant (a gap), another
station, and an effective offset that is not the bound reference's frame. `level_correction_apply(float8, jsonb)` is
NULL-safe (any missing or mistyped numeric field gives NULL, never a clamp) and uses the same rule as Python for a
stage distance below 1e-12 (zero), because Postgres raises when a product underflows to zero or a difference
overflows. Python enforces the slope floor and the 1e6 m pivot/range cap when a record is FROZEN (applied), not
when a stored row is loaded: migration 0104 permits any |slope| <= 0.2 and any finite pivot/range, and listing
corrections must keep working for every such row (a test loads a persisted 1e-13 slope with a 1e300 pivot). Such a
record raises `ValueError` when applied; M6b's activation must refuse it up front. (11) The helpers have no PUBLIC EXECUTE; the worker (the role that runs the guard) has
it; `docker/bootstrap-roles.sql` re-narrows them after a restore. (12) The upgrade locks both evidence tables
(SHARE ROW EXCLUSIVE) before scanning them for pre-existing keys, so an in-flight insert cannot slip past; the
downgrade locks them ACCESS EXCLUSIVE. Both tables exist since 0068/0079, so no `to_regclass` guard is needed.
(13) The peak INVERSE is not under the discharge-direction gap rule: a forecast peak is converted with the rating
in force, and an expired or not-yet-started rating there keeps its own reporting (`rating_expired_at_peak`,
`begins_before_validity`) with or without a record. M6b decides whether a corrected equivalent on an expired rating
should instead be withheld (that adds an API status value, so it is not an M6a change). (14) A record or curve of
another station passed to a conversion is a programming error: `ValueError` (not a gap, not a stored rejection), also
for a record that does not cover the instant. `derive_discharge` checks the curve's station only when a record is
supplied (without one its behaviour is unchanged). (15) `tests/unit/test_level_correction_conversion_sites.py` is a
heuristic tripwire (aliases resolved, uses counted per function); it cannot follow values, `getattr`, `partial` or
star-imports, and review remains the control for those.

(16) Validity bound to the STORED curve: the capture guard and the provisional trigger compare the embedded
curve's `valid_from`/`valid_to` with the stored `rating_curves` row (the trigger already compared the whole
curve; the guard now does via `level_correction_validate(..., curve_id)`). The 0095 reader passes NULL and checks
the embedded copy only, on purpose: it reads immutable evidence and must not depend on a table that can later
close a curve (that would make old evidence unreadable). The insert-time binding plus the content hash and
the immutability triggers make the embedded copy equal to the stored one at capture. The test fixture
`open_curve=True` now opens the persisted curve (owner seed, triggers off) and no longer mutates an in-memory copy.

**M6a follow-ups (recorded, not done):** (a) Tiny-stage inverse ambiguity: two frame stages closer than about 1e-12 m
to the pivot map to one corrected value (the flush), so the peak inverse is not unique there; harmless for real
stages, to be bounded or documented in M6b. (b) Lock order: 0108 locks `rating_derived_discharge` then
`provisional_discharges`; a REPEATABLE READ session, or a provisional-first lock order elsewhere, can deadlock or
see the preflight scan on an older snapshot. The upgrade runs read committed under an owner; check this before a
production run, and decide a single lock order.
(c) Stale-curve race (Codex, round 4): the stored-curve validity check in the capture guard reads the curve without a row lock, so a
REPEATABLE READ writer can record evidence against a curve another transaction has just closed; a direct write can also name a
curve that is not tied to its delivery file. Nothing creates evidence until M6b. M6b must lock the curve for the check or require
the immutable delivery link. Also add a test for pivot/range exactly at the 1e6 m cap through the SQL insert guard.

**M6b must (scope note from M6a):** route the frozen record from the issued forecast's evidence into
`api/forecast_peak_comparison.py::_convert_peak` (today the live reader reads config bindings only); call the
expiry gate (`correct_frame_level` / `select_rating_for_corrected_level`) wherever it selects a curve for a
corrected level; pass an explicit `acknowledged` and the resolved offset to `check_stacks_on_proof_offset`; and
treat `correction_rating_gap` samples as gaps in the daily means.

### M6b. Apply in live paths behind per-station activation
The worker role has no SELECT on `level_corrections` (restricted on purpose), so
the forecast cycle cannot read corrections today. M6b adds a NEW reviewed worker
grant: SELECT on `level_corrections` (or a narrow security-definer reader that
returns only the active record's numeric fields, preferred: no free-text reasons
or names), plus an entry in the restricted-reader allowlist test naming the one
module that reads it. Reviewed as authorization work.

Needs the feed-offset source defined in M6a, and the activation route needs the
same sign-in principal as any lead write (so switching on waits for sign-in).

Forecast, derive, provisional and inverse apply the active record in stage space
then the rating, same effective-offset frame; the inverse inverts the clamped
residual explicitly; evidence frozen at issuance; issued forecasts never
rewritten. Activation (`level_correction_active`) is set by a lead via a route
needing the same principal as any lead write, refused unless corrected evidence
is persisted and verified; deactivation restores exact old behaviour.
Tests: golden test that stations with no active record (inactive stations) give
byte-identical outputs at every classified site; active constant/linear equal
manual apply-then-rate; apply/inverse round trip including the clamp and above
the checked range; activation refused without evidence; deactivation restores
golden output; routes 403/404 when writes are off; the worker can read only the
reviewed reader.

### M6c. Training source (gate first)
Gate (before any code): identify what training reads today per station (likely
`manual_import` discharge from the DHM import, `qc_passed`, no source filter) and
whether loading the CHWRR reference table into training would create a second
truth next to it (the DHM delivery's daily discharge and the DFL files may be the
same numbers). The default stays what each station reads now; nothing changes
silently. Only if the owner says yes to gap-filling (question 3) do we add a
CHECK migration for new `discharge_source` values (for example
`chwrr_with_converted_gap_fill`) and a controlled training reader for the
reference table, with an explicit reviewed grant change (the API role has
explicit SELECT on it for diagnosis; the worker/training role has none, on
purpose). CHWRR always wins; converted days carry distinct lineage; a model
records which series it trained on. Tests: existing stations unchanged
(golden); CHWRR beats converted for the same day; converted only on gap days and
marked; no reader mixes sources; the reference table stays unreadable to every
other worker path.

### M6d. Recompute and archive-key migration
Derived-history recompute with one curve per interval; archive keyed by
correction id (`uq_observation_versions_obs_curve` collision fix, legacy dedup
kept); ending or changing a past period triggers recompute; the "end in the
past" boundary rule is defined here; switching source is refused until a
recompute completed. Tests: past-period change updates derived rows and archives
old values; repeated corrections do not collide; ending a record recomputes.

## Risks

- A wrong correction silently shifts every forecast: per-station activation,
  preview with effect table, Correct-data capability only, and advisory suggestions that often say
  "no".
- Offsets of 4 to 40 mm sit inside sensor noise; applying them may add
  complexity for no gain.
- Station 450 vs CHWRR: 3-10 % high on about a fifth of days; gap-filling steps
  at the boundary. Mark and report, do not blend.
- Provisional feed offset until bindings are proven.
- 5-minute readings unchecked by QC.
- Writer login is off until R5 (opt-in enable flag and overlay); test
  principal tests do not prove real sign-in.
- Live-database migrations: M2-write (0112 or later), M6a, M6d (and M6c if approved). Each needs
  dump-copy up and down.
- Hindsight leakage remains a named follow-up.
- `docs/workflow.md` referenced by AGENTS.md is missing on main.

## Non-goals

Auto-apply without a person; second-person approval; correction in discharge
space; quadratic methods; drift alarms; skill flagging; automatic single-reading
correction; changing rating tables; production deployment; the single-reading
correction layer until the owner asks for it.

## Questions for the owner

Questions 1-12 are all answered: see "Owner answers (2026-12-11)" below; the recommendations listed here are history. Question 8 is moot (no screen entry, owner answer 8). The Correct-data capability sits in the Hydrologist bundle (owner decision 2026-12-15).

1. **Do we apply corrections at all for the two pilot stations?** The measured
   differences are a few millimetres to four centimetres and move between
   periods. Recommendation: build the screen and the "is it stable" check first;
   switch live use on only where the check passes.
2. **Should the system ever apply a correction by itself?** Recommendation: no;
   it suggests, a lead accepts.
3. **May a model learn from a discharge we calculated from water level on days
   when CHWRR has no value, and what do models learn from today?** We believe
   training uses the delivered manual discharge; this must be confirmed before
   anything changes. Recommendation: confirm that first, keep each station on
   what it reads now, and allow calculated values only for gap days, marked,
   never replacing a CHWRR value.
4. **Does the 3 to 10 percent difference at station 450 matter for gap days?**
   On about a fifth of days the calculated discharge is higher than CHWRR.
   Recommendation: accept it for gap days only and show it in the preview.
5. **How should the "is it stable" check treat a correction that always points
   the same way but changes size from period to period (station 280)?**
   Recommendation: show it and suggest nothing; the lead decides.
6. **Are the starting thresholds of that check acceptable?** They are provisional
   numbers. Recommendation: accept them as advice only, adjust after the first
   months, and let a lead always add a correction by hand.
7. **Should writing corrections from the screen use its own database login, or
   stay operator-only?** (Here "login" means a database account, not a person's
   sign-in.) A separate login is needed for the screen to write
   safely, but it is a new account with its own password to look after.
   Recommendation: a separate login, switched off until you turn it on.
8. **Who may enter manual gauge readings, and which gauge reference is assumed
   for them?** No role has this today. Recommendation: leads only for the MVP,
   and "assumed same as the rating" as the default, changeable to "confirmed".
9. **Do we want a way to fix a single wrong reading now?** Recommendation: not
   yet; end the wrong entry and add a new one.
10. **Which quality limits should apply to the 5-minute readings that nobody
    checks yet?** Until you decide, suggestions on them are labelled unchecked.
    Recommendation: use the same limits as for the 10-minute readings
    (jump size per reading shrinks in proportion to the shorter time between
    readings), and treat this as the answer to the open thresholds decision.
11. **For each pilot station, do we write down that the automatic sensor and the
    rating tables use the same zero?** Until this is recorded, every result is
    shown as provisional. Recommendation: record "assumed same" where you
    believe it, and change it when DHM confirms.
12. **Must the Stage 2 rollout wait for the sign-in security review?**
    Recommendation: the read-only parts and the preparation can go ahead; any
    switch that lets a person write from the screen waits for the review.

## Owner answers (2026-12-11)

1. **Corrections: yes**, applied per period (each with its own start and end), because CHWRR also corrects some periods differently. Where the difference moves over time, the shape matters: see 5.
2. **Never automatic.** A hydrologist applies a correction (the admin dashboard mockup already shows this); the suggestion is advice. Wording "a lead accepts" in this plan reads "a hydrologist".
3. **Calculated discharge may train a model on days with no CHWRR value**, marked as calculated, never replacing a CHWRR value. All three routes to a correction are wanted in the end: CHWRR-supplied, hydrologist-entered, measured from overlapping readings.
4. **Up to 20 % error is accepted on gap days.** The explanation for hydrologists belongs to the deployment's own documentation, not this repo. The training and forecast datasets must be fully transparent: each value shows its source (CHWRR or calculated), the correction used, and the rating version.
5. **The head hydrologist wants a linear correction over time as well as a constant shift** (for example +1.9 cm at the start of a period to +4.1 cm at the end). New required shape: today only constant and level-dependent shapes exist (records, suggestion rule, and the M6a evidence/seam). Plan it with the write side; every correction needs an end date so a drift never extends past the last gauge visit. The time-linear shape is planned and its stored shape and evidence are implemented (M-T1, migration 0110) in [2026-12-12-level-correction-time-linear.md](2026-12-12-level-correction-time-linear.md); the write route, screen and suggestion are not.
6. **Thresholds: advice only**, adjust after the first months.
7. **Separate database login for writing corrections, switched off until the owner turns it on.**
8. **Manual gauge readings enter by file import only**, as a defined workflow ("here is the file, ingest it") that reports conflicts (the importer already does: dry run by default, differences reported, supersede only when asked). No screen entry for now.
9. **No single-reading fix**; end the wrong entry and add a new one.
10. **5-minute readings: same limits as 10-minute, jump limit scaled to the shorter interval; loose QC only**, CHWRR hardens over the season. CHWRR already filters raw data on ingest, so filtered values appear to us as gaps.
11. **Gauge zero points get their own metadata table**: automatic and manual gauges linked through a location, each able to carry its own datum, "assumed same" for now with an assumed/confirmed status. Today only one datum value exists on the station record and the sensor-to-curve offset is assumed zero. Not built yet.
12. **Sign-in review**: read-only parts and preparation go ahead now; any screen write waits for the security review.

### Open boundary question (owner, 2026-12-11)
Station data management (observation correction, consistent time series) may belong in a separate operational-hydrology data assistant, outside the forecast system, which would then receive only a consistent runoff series. Asked of CHWRR whether they have a data-management system that allows offset correction. Until they answer: **minimum effort**, nothing is built beyond the merged read-only comparison and suggestions and the inactive M6a groundwork. If CHWRR already has such a system, the write side (M2-write, M6b-d) shrinks to consuming its corrected data. Fallback boundary: simple QC checks plus a hydrologist-entered correction (constant or linear over time), raw data preserved, history kept; rating shifts, formal approval and reprocessing stay out of scope.
