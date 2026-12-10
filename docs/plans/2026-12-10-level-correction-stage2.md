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
  (the parent plan cited 144; re-check), `rated_threshold_codec.py:80`,
  `skill/rated_thresholds.py:88`, `level_correction_diagnosis.py:554-660`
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
against CHWRR. The diagnosis route is NOT in the map OpenAPI contract (Plan 402
covers map routes only), so this plan adds a separate committed contract file
`docs/api/level-correction-openapi.json` and a test that the app matches it.
Cost: the overlap default needs a bounds query over automatic readings; it must
use the existing station/timestamp index and a bounded scan, and fit inside the
20 s statement timeout the diagnosis already runs under (the token-stamp row
lock lasts the request). Test: bounds query on a 500k-row synthetic series stays
well under the timeout and falls back to the 90-day default if it would not.

**Write side (migration 0108, HIGH RISK: authorization and live-DB grants).**
- Writer role: a new database role `sapphire_correction_writer` (NOLOGIN, used
  by the API through a second connection or `SET ROLE`; recommendation: separate
  pool) holding INSERT, column-scoped UPDATE (`valid_to` and end fields only) and
  SELECT on `level_corrections`. `sapphire_api` itself stays read-only.
- Guards: the overlap, tenant and end-only triggers are re-created to fire for
  `sapphire_operator` OR `sapphire_correction_writer` (not only `session_user =
  'sapphire_operator'`). Bootstrap's `operator_guard_ok` block and
  `tests/integration/db/test_operator_grant_matrix.py` are extended.
- Down migration restores the 0104 triggers and revokes the grants; checked up
  and down on a dump copy, like 0104.
- Capability code: replace `ck_human_station_grants_permission`, the grant CLI
  and the 0062 trigger together; extend `HumanPermission` and
  `HumanPrincipal.allows` to the capabilities; keep existing grants; do not map
  existing publishers to Lead. This is real work and part of 0108, not a note.
- Default-off setting `level_correction_writes_enabled` (default false). When off,
  all write routes return 404 and the writer pool is not opened.
- Preview digest: SHA-256 over canonical JSON of (station, method, parameters,
  checked range, valid_from/valid_to, fit window, the ids and versions of every
  rating curve used, and the digests of the manual/automatic input sets: row
  count plus max `imported_at`/ingest timestamp). The add call must carry it and
  the server recomputes it; a mismatch is refused. Short-lived signing is not
  needed.
- `stacks_on_proof_offset`: the API role cannot read the feed offset (restricted
  evidence tables). In M2 a write is refused with "offset unknown" unless the
  station is recorded as same-zero (offset 0) or the lead states the offset is 0
  by explicit acknowledgement; real enforcement moves to M6a.
- "End in the past": before M6 a correction has no effect, so M2 accepts only an
  end after `valid_from`; the boundary rule against recompute and issued
  forecasts is defined in M6d.

Acceptance tests.
1. Hydrologist can read, gets 403 on writes. Writes are 404 when the setting is off.
2. A lead with a grant on station A cannot write on station B or another
   tenant; this is enforced at the database too: the trigger fires for the
   writer role (test as that role on PostGIS, not only through the route).
3. Add with a stale or mismatched digest is refused, including when the
   parameters are identical but the inputs changed (new manual readings or
   curve version).
4. Overlapping add is refused by the database for the writer role; change =
   end plus add is atomic (forced failure leaves the old record open); end is
   the only update the writer can do (a direct UPDATE of parameters fails).
5. Each write has an audit row naming the verified test principal and a
   mandatory reason.
6. Diagnosis without `from`/`to` on historical-only data returns the overlap.
7. Discharge preview shows CHWRR, manual-converted, automatic raw and corrected
   and asserts the existing gap names `PROVISIONAL` and `unchecked inputs`
   and `binding_not_read` where they apply.
8. Contract test against the committed file; migration up/down on a dump copy;
   existing human grants survive the CHECK rewrite.

## M4a. Automatic suggestions (on demand, no table, advisory)

A request recomputes the diagnosis on the pooled window and on N non-overlapping
sub-windows (default 4) and returns one of `constant`, `linear`,
`no_correction_justified`, `consistent_sign_unstable_size`, `insufficient_data`.
Nothing is stored. A lead can still add any correction by hand through M2; the
rule only informs.

Rule (thresholds PROVISIONAL, owner-tunable): per sub-window, the offset with
its standard error (MAD/sqrt(n) from the pair count). Propose a correction only
if every sub-window offset is within 2 standard errors of the pooled offset and
the pooled offset exceeds 2 pooled standard errors. If the signs agree but sizes
are not consistent, report `consistent_sign_unstable_size` separately, with the
range (this is station 280: all windows the same sign, range 0.022 m on a pooled
median of about 0.03 m); if the pooled offset is within noise, report
`no_correction_justified` (station 450: 0.004-0.008 m). Whether the
dry-run numbers actually land in those buckets must be computed offline on the
pilot files (local-only fixtures) before the thresholds are fixed; the acceptance
tests below use synthetic data only. Auto-apply is out of scope.

Acceptance tests (synthetic, known offsets).
1. Stable offset across windows -> `constant` with that value.
2. Same sign, magnitude varying beyond the error band ->
   `consistent_sign_unstable_size` (not `no_correction_justified`).
3. Offset within noise -> `no_correction_justified`; standard error scales with
   pair count (more pairs, smaller band).
4. Too few pairs -> `insufficient_data` with the missing count.
5. Linear only if residual spread < 0.8x constant and support is met; never past
   the bounds.
6. PROVISIONAL and unchecked-inputs flags carried through.
7. Database unchanged after a request.
8. A hand-added correction that the rule would not suggest is accepted by M2.

## M5. Manual-gauge reading entry (single-reading correction layer deferred)

Entry only. Decision needed: `manual_stage_readings` requires `delivery_id`,
`source_file`, `stage_reference` (two import values), and operator-only guards.
Recommendation: a SEPARATE table `manual_stage_entries` (new migration) holding
person-entered readings (station, timestamp UTC, `stage_m`, entered_by person,
entered_at, `stage_reference`, optional note, `ended_at` and `ended_by`), with
the same protection class (excluded from blanket SELECT and the table browser,
named API grants, writer-role guards and tenant trigger). The diagnosis and
M2 read the UNION of imported current rows and entries. Altering the 0103 table
would force fake delivery ids and mix two guard regimes.

"Raw never modified" for entries: an entry is never edited. A wrong entry is
ended (`ended_at`) and a new entry added; the diagnosis uses only non-ended
entries. This is the same add/end-only rule as records; it is not the importer's
`--supersede`, which stays operator-only on imported rows. A conflicting entry on
an existing imported timestamp is refused (the operator supersedes imports).

Capability: no locked bundle contains "enter readings" (Hydrologist = View +
Review; Lead = Hydrologist + Correct data + Publish + Manage). Recommendation
for the MVP: entry is restricted to Leads under Correct data; the bundles stay
unchanged. Owner question below.

Hydrologists see discharge: the entry form shows converted discharge and the
CHWRR value for that day if present (read side only).

Acceptance tests.
1. Local time to UTC conversion (historical date, midnight).
2. Lead can enter; Hydrologist cannot (403); out-of-grant station and
   cross-tenant refused (trigger, writer role).
3. Conflicting entry on an imported timestamp refused; imported rows unchanged.
4. Ending an entry removes it from the diagnosis; the entry row remains.
5. Worker role and table browser cannot read the table.
6. Audit per entry and per end with the verified person.
7. Diagnosis counts entries and imported readings separately.

## M6. Link into rating, training, forecast (HIGH RISK), split in four

### M6a. Evidence, guards, function changes, golden tests. No activation.
The parent plan's "Must be resolved in the Stage 2 design" list carries over as
criteria: capture guard (`0080:285`, `0085:210`), replace
`forecast_rating_input_history` (0095) keeping SECURITY DEFINER, `search_path`,
REVOKE/GRANT, frozen fingerprinted evidence, protected provisional writer,
expired-curve gap handling, and the `stacks_on_proof_offset` enforcement against
the effective feed offset (this is where it moves from M2). Every conversion site
gets a classification (corrected / exempt with reason).
Mechanism for "new conversion site must be classified": a test greps `src/` for
`RatingConverter`, `.convert(` on converters and `convert_provisional_level` and
compares the (file, call) list to a committed allowlist; an unlisted site fails.
Start list (lines re-checked on main 2026-12-10): corrected `rating_derived.py:135`,
`provisional_discharge.py:127`, `station_rating.py:148-154`,
`forecast_peak_comparison.py:310`(inverse); exempt `station_rating.py:126,175,180`,
`rated_threshold_codec.py:80`, `skill/rated_thresholds.py:88`,
`import_dhm_delivery.py:339`, `rating_delivery.py:187`; preview-only
`level_correction_diagnosis.py`. Re-verify each at implementation.
Tests: golden (no record => identical output at every site), pre-M6a frozen rows
still readable, guard trigger insert test, history readers, a correction
crossing a rating-table endpoint.

### M6b. Apply in live paths behind per-station activation
Forecast, derive, provisional and inverse apply the active record in stage space
then the rating, same effective-offset frame; the inverse inverts the clamped
residual explicitly; evidence frozen at issuance; issued forecasts never
rewritten. Activation (`level_correction_active`) is set by a lead via a route
that needs the same principal as any lead write, is refused unless corrected
evidence is persisted and verified, and deactivation restores exact old
behaviour. Tests: active constant/linear equal manual apply-then-rate at every
classified site; apply/inverse round trip including the clamp and above the
checked range; activation refused without evidence; deactivation restores golden
output; routes 403/404 when writes are off.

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

1. **Do we apply corrections at all for the two pilot stations?** Measured
   differences are a few millimetres to four centimetres and move between
   periods. Recommendation: build the screen and the "is it stable" check first;
   switch live use on only where the check passes.
2. **Should the system ever apply a correction by itself?** Recommendation: no;
   it suggests, a lead accepts.
3. **May a model learn from a discharge we calculated from water level on days
   when CHWRR has no value?** Recommendation: yes, only on those gap days,
   clearly marked, never replacing a CHWRR value.
4. **What do models train on today, and would using the CHWRR daily values create
   a second source of truth?** We believe training reads the delivered manual
   discharge. Recommendation: confirm that first and keep each station on what
   it reads now.
5. **Does the 3-10 % disagreement at station 450 matter for gap-filling?** On
   about a fifth of days the calculated discharge runs higher than CHWRR.
   Recommendation: accept it for gap days only, show it in the preview, and
   revisit if gaps are long.
6. **Who may enter manual gauge readings?** No role has this today.
   Recommendation: leads only for the MVP.
7. **Is the stability check acceptable?** It says "no correction justified" for
   small noisy offsets and "same direction, unstable size" for station 280's
   case; the thresholds are provisional. Recommendation: accept as advice only;
   a lead can still add a correction by hand. What should happen when every
   window agrees on direction but not on size? Recommendation: show it, suggest
   nothing, let the lead decide.
8. **Do we want a way to fix a single wrong manual reading now?**
   Recommendation: not yet; end the wrong entry and add a new one. Revisit after
   corrections have been used.
9. **What limits apply to the 5-minute readings?** Until decided, suggestions on
   them are labelled unchecked. Recommendation: reuse the 10-minute limits scaled
   to the shorter interval.
10. **Do we accept that screen writes stay off in shared deployments until the
    sign-in security review is done?** Recommendation: yes; the operator command
    is the only way to write meanwhile.
11. **Do we declare the automatic sensor's zero offset against the rating for
    each pilot station (including "assume same")?** Until it is recorded, every
    result is labelled provisional. Recommendation: decide per station now,
    recording "assumed same" where you believe it, and correct it when DHM
    confirms.
12. **AGENTS.md points to a workflow document that no longer exists. Who restores
    or removes the pointer?**
