---
status: READY
ready_scope: M2-read, M4a and M6a only. M2-write, M5, M6b, M6c, M6d are NOT READY (owner answers and the sign-in security review pending).
created: 2026-12-10
parent: docs/plans/2026-12-09-level-correction-alignment.md
related: docs/plans/2026-12-09-local-human-sign-in.md
---

# Level correction, Stage 2: review, suggest, enter, apply

Design. READY scope is limited to M2-read, M4a and M6a (independently reviewed in this exact text, 2026-12-10); no agent may implement any other milestone. M6a changes the live capture guard and a SECURITY DEFINER function: its implementation needs independent Claude + Codex patch reviews and the owner approves the PR. Stage 1 (manual stage table,
CHWRR reference discharge table, `level_corrections` table with the pure apply
function, read-only diagnosis endpoint) is merged. Stage 2 makes corrections
usable by people and, last, effective in the live paths.

**Renumbering.** The parent plan's Stage 2 list used M2/M4a/M5/M6 for other
things. This plan uses the owner's new labels; mapping:

| This plan | Parent plan label |
|---|---|
| M2 reviewer screen and API (view, add, end) | M4a write routes |
| M4a automatic suggestions | new |
| M5 manual-gauge reading entry (single-reading correction deferred) | M6 |
| M6 link into rating, training, forecast (split M6a-M6d below) | M2 apply + M5 recompute |

## Decisions carried in (not reopened)

- Three capability bundles only: Hydrologist (hydrologist + consultant) = View +
  Review; Lead (shift lead + head) = Hydrologist + Correct data + Publish +
  Manage; Administrator. Code checks capabilities, never role names. Leads may
  correct during testing.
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
4. Residual clamp +-1 m; linear recommended only when its residual spread is
   below 0.8x the constant's. Both stay as shipped.
5. 5-minute automatic readings are not checked by QC yet (owner threshold
   decision pending); suggestions on them are labelled "unchecked inputs".

## Facts checked against origin/main (b85bd0f5c, 2026-12-10)

- `sapphire_api` has SELECT only on `level_corrections`, `manual_stage_readings`,
  `reference_daily_discharge` and its delivery ledger
  (`docker/bootstrap-roles.sql` ~1228-1252). INSERT/UPDATE on them belong to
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

| Piece | Needs sign-in M2-M5 (NOT READY, security review pending)? | Buildable now on existing token auth? |
|---|---|---|
| M2 read side | No | Yes (reviewer/admin tokens, like the diagnosis route) |
| M2 write routes | Yes for verified-person attribution and browser use | Backend and tests with an injected test principal; wired up later; OFF by default |
| M4a suggestions (on demand, no table) | No | Yes |
| M5 entry | Yes for attribution | Backend with test principal; operator CLI is the interim path |
| M6a evidence and function changes, no activation | No | Yes |
| M6b apply behind activation | Activation and source routes need the same principal as any lead write | Code yes; switching on waits for sign-in and review |
| M6c training source | No (but needs owner answers) | Yes after gate |
| M6d recompute | No | Yes |

**Migrations.** Migration `0108` ("API write grants and guards") is the FIRST
Stage 2 migration (0107 is head). Later ones, numbered at merge: M5 (entry table
or columns), M6b/M6c (discharge_source CHECK, only if the owner says yes to new
values), M6d (archive key per correction id), and the 0095 function replacement
in M6a. M2 read, M4a: none.

Ordering: M2 read and M4a in parallel; 0108 + M2 write (test principal, off by
default); M5 entry; M6a -> M6b; M6c only after its gate; M6d; sign-in wire-up as
it clears. The single-reading correction layer (old M5b) is deferred until M2 and
M4a show that corrections are wanted; M6's reading-correction use then becomes a
later increment.

## M2. Reviewer screen and API: view, preview, add, end

Two milestones: **M2-read** (no migration, buildable now) and **M2-write**
(migration 0108, behind the sign-in review).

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

**Write side (migration 0108, HIGH RISK: authorization, grants, live DB).**

*Writer role (F1).* The 0104 guards fire `WHEN (session_user =
'sapphire_operator')`. `SET ROLE` does not change `session_user`, and a NOLOGIN
role can never be one. So the writer is a separate LOGIN role,
`sapphire_correction_writer`, with its own connection pool and its own
password-convergence block in `docker/bootstrap-roles.sql` modelled on the
operator's (Plan 510 block, ~1016-1100: create-if-missing, attribute
normalisation, membership revocation, owned-object check, REVOKE-all baseline,
then explicit grants). `SET ROLE` and `SET SESSION AUTHORIZATION` are forbidden
for this path (a unit test greps the writer pool code, and an integration test
shows a `SET ROLE` write is not guarded). `sapphire_api` stays read-only.

*Guards and the operator_guard_ok check (F2).* `operator_guard_ok`
(~1104-1166) requires every guard trigger's WHEN text to equal exactly the
operator predicate, with hard-coded counts. 0108 therefore specifies:
- exact new predicate text for the `level_corrections` and entries triggers:
  `(SESSION_USER = ANY (ARRAY['sapphire_operator'::name,
  'sapphire_correction_writer'::name]))` as the catalog renders it (the exact
  string is copied from a test database, not written by hand);
- per-row expectations for each new trigger (function name and trigger-type
  oracle value) and the new total (counts updated for 0108 and, if M5 lands, the
  entries table: 3 more triggers);
- writer grants are issued inside a block gated on that check, like the
  operator's, so a drifted trigger leaves the writer with no grants;
- add the writer to every hard-coded role list in the bootstrap (REVOKE loops
  ~340, 359, 395, 413; input_lineage exposure ~429, 463, 486; SET-reachability
  and membership checks ~499, 531) and to the REVOKE-all baseline;
- tests: extend `tests/integration/db/test_operator_grant_matrix.py` (writer
  matrix) and `tests/integration/db/test_role_bootstrap.py` (convergence,
  membership, lists).

*Writer's full grants (F3), nothing else:* SELECT on `stations` and `tenants`
(the tenant guard), INSERT on `audit_log` and USAGE on `audit_log_id_seq`,
SELECT on `manual_stage_readings` and, after M5, the entries table (for the
conflict check), INSERT and column-scoped UPDATE (`valid_to` and end fields
only) plus SELECT on `level_corrections`. A grant-matrix test asserts the exact
set.

*Tenant and grants (F6).* The database trigger enforces tenant `chwrr` only.
Per-station grants (`human_station_grants`) are application-level: the route
checks them, the database does not. Multi-tenant writes are unsupported in
Stage 2 (a station of another tenant is refused by the trigger).

*Attribution (F7).* Until sign-in clears, the person recorded
(`requested_by`, and `entered_by` in M5) is asserted by the application layer from
the principal, not proven by a login. The audit row says so. Interim path: the
operator CLI writes (as today, handle in audit detail).

*Pool settings (F8).* The writer pool sets its own `statement_timeout` (5 s) and
`lock_timeout` (2 s): the insert trigger takes a station-keyed advisory lock, so
a stuck holder must fail the request, not hang it.

*Capability code.* Replace `ck_human_station_grants_permission`, the grant CLI
and the 0062 trigger together; extend `HumanPermission` and
`HumanPrincipal.allows` to capabilities; keep existing grants; do not map
existing publishers to Lead.

*Switch.* `level_correction_writes_enabled` default false: write routes return
404 and the writer pool is not opened.

*Guard predicate per row.* The `operator_guard_ok` VALUES list gets a
per-row predicate column: the 0103-0105 triggers and all older triggers keep
the operator-only predicate; only the new 0108 triggers carry the
operator-or-writer predicate. The guard functions' error messages say
"operator"; 0108 rewords them ("operator or correction writer").

*Plumbing like the operator role.* `docker/bootstrap-roles.sh`, a password
variable and secret-file env var, a compose overlay, `tests/unit/deploy/
test_compose_*`, `docs/standards/cicd.md` and `docs/standards/security.md`,
and the first-block session-termination logic of the bootstrap (rows ~45-200).

*Writer login off by default (sign-in plan R5, 2026-12-14).* The convergence block must create the writer `NOLOGIN` with no password unless an explicit bootstrap enable flag is set (flag sets LOGIN and password); the secret is mounted only by an opt-in overlay; exit items: grant-matrix test "login disabled by default" and a write-route matrix test (every write route requires a signed-in person plus the station grant). See `2026-12-09-local-human-sign-in.md` R5.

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
as same-zero or the lead acknowledges offset 0; real enforcement moves to M6a.
An end in the past is rejected before M6 (a correction has no effect yet); only
an end after `valid_from` is accepted; the boundary rule is M6d.

Acceptance tests (M2-write).
1. Hydrologist gets 403 on writes; writes are 404 when the setting is off.
2. Connecting as the writer LOGIN role (not via SET ROLE): a station of another
   tenant is refused by the trigger; an overlapping add is refused; a direct
   UPDATE of parameters fails; end is the only update. Route-level: a lead with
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
Nothing is stored. A lead can still add any correction by hand (M2-write); the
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
`no_correction_justified` and `insufficient_data` propose none (a lead can still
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

## M5. Manual-gauge reading entry (single-reading correction layer deferred)

Entry only. `manual_stage_readings` (0103) requires `delivery_id`,
`source_file`, `stage_reference`, `imported_by/at`, has supersede columns, a
unique current index and operator-only guards. So person-entered readings go to
a SEPARATE table `manual_stage_entries` (own migration): station, timestamp UTC,
`stage_m`, `stage_reference`, `entered_by`, `entered_at`, optional note,
`ended_at`, `ended_by`.

Protection checklist for the new table (all named in the tests):
- excluded from the blanket SELECT (bootstrap ~563-580) and added to the
  restricted-table lists;
- `tests/unit/test_restricted_reference_readers.py`: today each restricted
  table has an ALLOWED set of 5 modules; the new table's set is stated
  explicitly: the diagnosis path (reader), the writer path (insert and the
  conflict check), the operator CLI, the migration and the bootstrap check; the
  writer's SELECT on `manual_stage_readings` for the conflict check adds the
  writer module to that table's set too;
- excluded in `api/routes/tables.py`;
- guard triggers for INSERT/UPDATE/TRUNCATE with the writer-or-operator
  predicate, trigger-type oracle entries, operator-guard counts updated, and a
  `to_regclass` branch so a downgrade or older database passes the check;
- grants: writer INSERT and column-scoped UPDATE (`ended_at`, `ended_by`) and
  SELECT; API SELECT; no worker access; operator SELECT/INSERT for the interim
  CLI.

Relation to "raw never modified": an entry is never edited; a wrong entry is
ended and a new one added; the diagnosis uses non-ended entries. This is not the
importer's `--supersede` (operator-only, imported rows). An entry on an
existing imported timestamp is refused by a DATABASE trigger on the entries table
(a new guard function that checks `manual_stage_readings` for a current row;
the operator-guard counts change accordingly), not by an application check,
which would race with the importer.

Diagnosis reads the UNION of current imported rows and non-ended entries. Entries
need a `stage_reference`; default `assumed_same_as_rating` (same as imports),
overridable to `confirmed_same_as_rating`; owner question.

Interim path before sign-in: an operator CLI writes entries into this
writer-guarded table, with the operator handle as application-asserted
`entered_by`. Capability: no locked bundle contains "enter readings";
recommendation: Leads only (under Correct data), bundles unchanged.

Acceptance tests.
1. Local time to UTC (historical date, midnight).
2. As the writer LOGIN role: other-tenant refused by trigger; Lead with grant
   can enter, Hydrologist cannot (403); out-of-grant station refused by the
   application check.
3. Conflicting entry on an imported timestamp refused; imported rows unchanged.
4. Ending an entry removes it from the diagnosis; the row remains.
5. Protection: worker role and table browser cannot read the table; the
   restricted-reader test passes with exactly one reader; operator-guard check
   passes with the new counts and the downgrade branch; writer cannot UPDATE
   other columns.
6. Audit per entry and per end, marked application-asserted.
7. Diagnosis counts entries and imported readings separately and uses the
   default `stage_reference`.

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
`0108_level_correction_evidence`, so the "0108 API write grants" migration of M2-write is renumbered to the next
free number (0109 or later, at merge). (2) Where the correction lineage lives: in the evidence JSON, not a column.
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
  preview with effect table, lead only, and advisory suggestions that often say
  "no".
- Offsets of 4 to 40 mm sit inside sensor noise; applying them may add
  complexity for no gain.
- Station 450 vs CHWRR: 3-10 % high on about a fifth of days; gap-filling steps
  at the boundary. Mark and report, do not blend.
- Provisional feed offset until bindings are proven.
- 5-minute readings unchecked by QC.
- Sign-in security review open: writes stay off in shared deployments; test
  principal tests do not prove real sign-in.
- Live-database migrations: 0108, M5, M6a, M6d (and M6c if approved). Each needs
  dump-copy up and down.
- Hindsight leakage remains a named follow-up.
- `docs/workflow.md` referenced by AGENTS.md is missing on main.

## Non-goals

Auto-apply without a person; second-person approval; correction in discharge
space; quadratic methods; drift alarms; skill flagging; automatic single-reading
correction; changing rating tables; production deployment; the single-reading
correction layer until the owner asks for it.

## Questions for the owner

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
Station data management (observation correction, consistent time series) may belong in a separate operational-hydrology data assistant, outside the forecast system, which would then receive only a consistent runoff series. Asked of CHWRR whether they have a data-management system that allows offset correction. Until they answer: **minimum effort**, nothing is built beyond the merged read-only comparison and suggestions and the inactive M6a groundwork. If CHWRR already has such a system, the write side (M2-write, M5, M6b-d) shrinks to consuming its corrected data. Fallback boundary: simple QC checks plus a hydrologist-entered correction (constant or linear over time), raw data preserved, history kept; rating shifts, formal approval and reprocessing stay out of scope.
