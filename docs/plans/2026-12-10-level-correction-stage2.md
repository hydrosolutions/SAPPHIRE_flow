---
status: DRAFT
created: 2026-12-10
parent: docs/plans/2026-12-09-level-correction-alignment.md
related: docs/plans/2026-12-09-local-human-sign-in.md
---

# Level correction, Stage 2: review, suggest, enter, apply

Design only. Not READY; no agent may implement it. Stage 1 (manual stage table,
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

**Read side (no migration).** Extend `api/routes/api_level_correction.py`: list
records (open and ended), one record, diagnosis with explicit `from`/`to`
(default: the overlap of manual and automatic series) and the discharge preview
against CHWRR.

*Contract file.* The diagnosis route is not in the map contract (Plan 402). Add
`docs/api/level-correction-openapi.json`, generated by taking `app.openapi()`
and keeping the paths under `/api/v1/stations/{id}/level-correction` (prefix
filter). The test copies `tests/unit/api/test_map_contract.py`: it regenerates
and compares, so drift fails in BOTH directions (route added without updating
the file, file entry without a route). Write routes that are off by default are
still in the schema (off is a runtime 404, not an absent route).

*Bounds query.* The overlap default needs a bounds query over automatic
readings; it must use the station/timestamp index and a bounded scan, within the
20 s statement timeout the diagnosis runs under. If the bounds query would time
out or is too large it returns an explicit error ("overlap window could not be
determined, pass from and to"), never an empty window. Test on a 500k-row
synthetic series: fast path under the timeout; forced timeout gives the explicit
error, not an empty result.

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

Acceptance tests.
1. Hydrologist can read, gets 403 on writes; writes are 404 when the setting is off.
2. Connecting as the writer LOGIN role (not via SET ROLE): a station of another
   tenant is refused by the trigger; an overlapping add is refused; a direct
   UPDATE of parameters fails; end is the only update. Route-level: a lead with a
   grant on station A is refused on station B by the application check.
3. Stale or mismatched digest refused, including identical parameters with
   changed inputs: one value or one qc_status changed inside the fit window with
   unchanged row count and max timestamp; and new readings AFTER the fit window
   do not change the digest.
4. Change = end plus add is atomic (forced failure leaves the old record open).
5. Each write has an audit row with the principal and mandatory reason, marked
   application-asserted.
6. Diagnosis without `from`/`to` returns the overlap; forced bounds timeout
   returns the explicit error.
7. Discharge preview asserts the existing gap names `PROVISIONAL`,
   `unchecked inputs`, `binding_not_read` where they apply.
8. Contract test both directions; migration up and down on a dump copy;
   existing human grants survive the CHECK rewrite; `operator_guard_ok` passes
   with the new predicate and counts, and a tampered trigger removes the writer
   grants; grant matrix and role bootstrap tests pass; a stuck advisory lock
   fails at `lock_timeout`.

## M4a. Automatic suggestions (on demand, no table, advisory)

A request recomputes the diagnosis on the pooled window and on N non-overlapping
sub-windows (default 4) and returns one of `constant`, `linear`,
`no_correction_justified`, `consistent_sign_unstable_size`, `insufficient_data`.
Nothing is stored. A lead can still add any correction by hand through M2; the
rule only informs.

Rule, thresholds as named constants in one module (provisional, owner-tunable):
`SUBWINDOW_COUNT = 4`, `MIN_PAIRS_PER_WINDOW`, `AGREEMENT_SE_FACTOR = 2.0`,
`NOISE_SE_FACTOR = 2.0`. Per sub-window offset with standard error (MAD/sqrt(n)
from the pair count). Propose a correction only if every sub-window offset is
within `AGREEMENT_SE_FACTOR` standard errors of the pooled offset and the pooled
offset exceeds `NOISE_SE_FACTOR` pooled standard errors. If signs agree but
sizes do not, report `consistent_sign_unstable_size` with the range (station
280: range 0.022 m, pooled about 0.03 m, all windows the same sign); if the
pooled offset is within noise, `no_correction_justified` (station 450:
0.004-0.008 m). Which bucket the real stations land in is computed offline on
the pilot files (local-only) before the constants are fixed; nothing here claims
it. Auto-apply is out of scope.

Acceptance tests (synthetic; buckets are hit by construction: data generated
with a known offset and noise, chosen so each bucket is guaranteed).
1. Stable offset -> `constant` with that value.
2. Same sign, magnitude varying beyond the band -> `consistent_sign_unstable_size`.
3. Offset within noise -> `no_correction_justified`; band shrinks with more pairs.
4. Too few pairs -> `insufficient_data` with the missing count.
5. Linear only if residual spread < 0.8x constant and support met; never past bounds.
6. PROVISIONAL and unchecked-inputs flags carried through.
7. Database unchanged after a request.
8. A hand-added correction the rule would not suggest is accepted by M2.
9. Changing a named constant changes the bucket as expected (constants are the
   only knobs).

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
- `tests/unit/test_restricted_reference_readers.py` ALLOWED list gets the one
  reader (the diagnosis path);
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
existing imported timestamp is refused.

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
The parent plan's "Must be resolved in the Stage 2 design" list carries over:
capture guard (`0080:285`, `0085:210`), replace `forecast_rating_input_history`
(0095) keeping SECURITY DEFINER, `search_path`, REVOKE/GRANT, frozen fingerprinted
evidence, protected provisional writer, expired-curve gap handling, and the
`stacks_on_proof_offset` enforcement against the effective feed offset.

Classification test for conversion sites (F11). A test walks `src/` with `ast`
and finds: calls to `RatingConverter.from_curve`, `convert_provisional_level`,
and any `.convert(` on a name or attribute assigned (anywhere in the same
function or module) from `RatingConverter.from_curve(...)` or a function that
returns a `RatingConverter` (so `converter.convert(x)` through a variable is
caught); it also flags `.stages` use from a converter. The result is keyed by
(file, enclosing function), not line, and compared with a committed allowlist
that records corrected / exempt (with reason) / preview-only. An unlisted site,
or a listed one that vanished, fails. Starting list (re-verify at
implementation): corrected `services/rating_derived.py`,
`services/provisional_discharge.py`, `services/station_rating.py::derive_discharge`,
`api/forecast_peak_comparison.py` (inverse); exempt
`services/station_rating.py` (other functions), `store/rated_threshold_codec.py`,
`services/skill/rated_thresholds.py`, `cli/import_dhm_delivery.py`,
`services/rating_delivery.py`; also classify the wrappers in
`services/rating_conversion.py` itself and `services/level_correction_diagnosis.py`
(preview-only).

Tests: golden (no record => identical output at every site), pre-M6a frozen rows
still readable, capture-guard trigger insert, both history readers, a
correction crossing a rating-table endpoint.

### M6b. Apply in live paths behind per-station activation
The worker role has no SELECT on `level_corrections` (restricted on purpose), so
the forecast cycle cannot read corrections today. M6b adds a NEW reviewed worker
grant: SELECT on `level_corrections` (or a narrow security-definer reader that
returns only the active record's numeric fields, preferred: no free-text reasons
or names), plus an entry in the restricted-reader allowlist test naming the one
module that reads it. Reviewed as authorization work.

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
   stay operator-only?** A separate login is needed for the screen to write
   safely, but it is a new account with its own password to look after.
   Recommendation: a separate login, switched off until you turn it on.
8. **Who may enter manual gauge readings, and which gauge reference is assumed
   for them?** No role has this today. Recommendation: leads only for the MVP,
   and "assumed same as the rating" as the default, changeable to "confirmed".
9. **Do we want a way to fix a single wrong reading now?** Recommendation: not
   yet; end the wrong entry and add a new one.
10. **How should we treat the 5-minute readings that nobody checks yet?** Until
    you decide, suggestions on them are labelled unchecked. Recommendation: apply
    the same checks as for 10-minute readings, scaled to the shorter interval.
11. **For each pilot station, do we write down that the automatic sensor and the
    rating tables use the same zero?** Until this is recorded, every result is
    shown as provisional. Recommendation: record "assumed same" where you
    believe it, and change it when DHM confirms.
12. **Must the Stage 2 rollout wait for the sign-in security review?**
    Recommendation: the read-only parts and the preparation can go ahead; any
    switch that lets a person write from the screen waits for the review.
