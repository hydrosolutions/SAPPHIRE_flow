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
| M5 manual-gauge reading entry and single-reading corrections | M6 |
| M6 link into rating, training, forecast | M2 apply + M5 recompute |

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

1. The offset suggestion is unstable across windows (station 280: 0.019 to
   0.041 m; station 450: 0.004 to 0.008 m, small against sensor noise). So a
   suggestion must show its spread across sub-windows and must be able to say
   "no correction justified".
2. The diagnosis default window is relative to now, so it is empty for
   historical data. The screen and API need an explicit period, defaulting to
   the span where both series overlap.
3. All results are PROVISIONAL because the feed offset is assumed 0. The screen
   carries that banner until the feed-to-curve binding is proven for the station.
4. Residual clamp is +-1 m. Linear is recommended only when its residual spread
   is below 0.8 times the constant's. Both stay as shipped.
5. 5-minute automatic readings are not checked by QC yet (owner threshold
   decision pending). Suggestions on them are labelled "unchecked inputs".

## Dependencies and what can be built now

| Piece | Needs sign-in M2-M5 (NOT READY, awaiting security review)? | Buildable now against existing token auth? |
|---|---|---|
| M2 read side (view corrections, diagnosis, discharge preview) | No | Yes (reviewer and admin tokens, as the diagnosis endpoint) |
| M2 write routes with named person | Yes for "who" to be a verified person and for browser use | Build and test with a test principal (an injected `HumanPrincipal`); wire-up waits |
| M4a suggestions (pure computation, read-only) | No | Yes |
| M4a auto-apply | Yes, plus M6 | Not before M6 and the owner decision below |
| M5 entry of readings | Yes for person attribution and browser entry | Backend and tests now with test principal; operator CLI path is the interim |
| M6 apply in live paths | No (it reads stored records) | Yes, but gated by the high-risk review and by an activation switch |

Ordering: M2 read side and M4a (parallel) -> M2 write (test principal) -> M6
(behind activation, per station) -> M5 -> sign-in wire-up as it clears. M5 is
independent of M6 for entry, but a reading correction only has an effect once
M6 reads it.

Nothing in this plan edits the sign-in plan. The capability bundles and the
`HumanPermission`/CHECK rewrite (parent plan, "Grants and roles") belong to M2
write and are not needed by the read side.

## M2. Reviewer screen and API: view, preview, add, end

Scope. Extend `api/routes/api_level_correction.py`.

- Read: list a station's records (open and ended, with who, why, basis, fit
  period, range); one record; diagnosis with an explicit `from`/`to` (default:
  the overlap of manual and automatic series, not now-relative) and the existing
  discharge preview against CHWRR. Hydrologist capability (View + Review).
- Write (Correct data capability, per-station grant): `POST` a candidate to
  preview (nothing stored, returns the effect table and the warnings: linear,
  surveyed datum, offset above 0.5 m, PROVISIONAL, unchecked inputs); `POST`
  to add, `POST` to end. Add and end are one transaction, tenant-checked,
  audited per person, via the Stage 1 store; no edit, no delete. The add call
  must quote the preview's digest so a lead cannot save something different from
  what was previewed. Closes the Stage 1 note (c): define an end in the past as
  rejected unless it lies after `valid_from` and after any recompute boundary.
- Enforce `stacks_on_proof_offset` against the station's effective feed offset
  (Stage 1 note d).
- Screen: station picker, period, stage chart (manual, automatic raw, automatic
  corrected), discharge chart with CHWRR, effect table, record history. Lives in
  the dashboard repository; this plan defines only the API contract (committed
  OpenAPI file, like Plan 402).

Acceptance tests.
1. Hydrologist token or principal can read but gets 403 on every write.
2. Lead with grant on station A cannot write on station B or another tenant.
3. Add with a stale or mismatched preview digest is refused; with a matching one
   it stores exactly the previewed parameters.
4. Overlapping add is refused by the database; change = end plus add is atomic
   (forced failure leaves the old record open).
5. Every write produces an audit row naming the verified person (test principal)
   and the reason; the reason is required.
6. Diagnosis with no `from`/`to` on a historical-only station returns the overlap
   window, not an empty result.
7. Discharge preview shows CHWRR, manual-converted, automatic raw and corrected,
   and reports the PROVISIONAL and binding gaps.
8. Contract test: the committed OpenAPI file matches the app.

Risk: the write routes are authorization code (high risk: needs the review). Until
sign-in clears, writes stay disabled by configuration in any shared deployment;
the operator CLI remains the only write path there.

## M4a. Automatic suggestions

Scope. Suggestions only, no silent effect. A scheduled or on-demand job per
station recomputes the diagnosis on rolling sub-windows (for example four
non-overlapping and one pooled) and stores nothing but a suggestion summary row
(or computes on demand; recommendation: on demand, no table, per MVP). A suggestion
is one of: `no_correction_justified`, `constant`, `linear`, `insufficient_data`.

Stability rule (new, from the dry runs): propose a correction only when (a) the
sub-window medians all have the same sign, (b) their range is below a fraction
(default 0.5) of the pooled offset or below the stated noise floor, whichever
is larger, and (c) the pooled offset exceeds the noise floor (default 0.01 m,
configurable). Otherwise report `no_correction_justified` with the numbers. By
this rule station 450 (0.004 to 0.008 m) would yield no correction and station
280 (0.019 to 0.041 m) would not pass (b) either; both are shown as "not stable
enough", which is the honest outcome.

Auto-apply: NOT part of this milestone. A suggestion becomes a record only when
a lead accepts it through M2. Automatic application without a person is a
separate owner decision (question 2) and is excluded here.

Acceptance tests (synthetic data with known offsets).
1. Stable known offset across windows -> `constant` with that value.
2. Windows with drifting or sign-flipping offsets -> `no_correction_justified`.
3. Offset below the noise floor -> `no_correction_justified`.
4. Too few pairs -> `insufficient_data` with the missing count.
5. Linear suggested only when residual spread < 0.8x constant and support is met
   (existing rule); never above the bounds.
6. Output carries the PROVISIONAL and "unchecked inputs" flags when they hold.
7. No write happens (database unchanged after a request).

## M5. Manual-gauge reading entry and single-reading corrections

Scope. Two things, separate layers, both add-only.

(a) Entry. A named person records a manual stage reading (station, local time as
read, stage in m) from the browser or API, replacing the operator-run file
import as the routine path. Writes `manual_stage_readings` (Stage 1 table) with
`entered_by`, `entered_at`, source `entry`. Same Nepal-local-time to UTC
conversion and plausibility checks as the importer. A conflicting value for an
existing timestamp is a correction, not an overwrite (below). Manual readings
stay out of `observations` (reasons in the parent plan).

(b) Single-reading correction. A new table `manual_reading_corrections`:
reading reference, corrected value, reason, who, when, `ended_at`. The raw
reading is never changed; readers use a view that returns the effective value
and flag it as corrected. Capability: Correct data (leads, during testing).
Corrections end by an end record, never an edit. Same layer idea for automatic
single readings is a non-goal here (QC flags already cover that).

Hydrologists must see discharge: entering a reading shows the converted
discharge and the CHWRR value for that day when present.

Dependency: browser entry needs sign-in (person attribution); backend and tests
use a test principal now. Needs a migration (new table; high risk: live
database) and a protected-table treatment like `manual_stage_readings` (excluded
from blanket SELECT and the table browser, named grants, tenant guard trigger).

Acceptance tests.
1. Entry converts local time to UTC correctly (historical date, midnight).
2. Entry on an existing timestamp with another value is refused; a correction
   record is the only way; the raw row is unchanged.
3. Effective-value view returns the correction and the flag; ended correction
   returns raw again.
4. A hydrologist cannot enter or correct; a lead outside the station grant
   cannot; cross-tenant refused by trigger.
5. Worker role and table browser cannot read the new table.
6. Diagnosis uses effective manual values and reports how many readings were
   corrected in the window.
7. Audit row per entry and per correction with the verified person.

## M6. Link corrected stage into rating, training, forecast (HIGH RISK)

Scope. The scientific and operational change. Stage 1's no-record-means-no-change
rule holds; activation is per station and explicit. Carry the call-site lists,
the frozen-evidence, the capture-guard, the 0095 function replacement and the
cutover items of the parent plan's "Must be resolved in the Stage 2 design"
section as acceptance criteria; they are not repeated here. Added constraints
from the owner decisions:

1. **Training truth.** The training reader for a discharge target reads CHWRR
   discharge where it exists. Converted-from-stage discharge (corrected
   automatic or manual stage through the rating) enters training only for days
   with no CHWRR value, carries a distinct `source`/lineage, and is never
   preferred over CHWRR. `discharge_source` records which series a model was
   trained on; the setting values become `chwrr`, `chwrr_with_converted_gap_fill`
   (default for stations with a reference table) and the existing two for
   stations without one. CHWRR daily values must first be exposed to training
   through a controlled reader; today they are deliberately unreadable by
   training and the worker (Stage 1 M0b). Lifting that is an explicit,
   reviewed grant change, tested so no other reader sees it.
2. **Forecast input.** Live forecast level -> discharge conversion applies the
   active correction in stage space, then the rating, using the same effective
   offset frame (decision 9 of the parent plan). Inverse (discharge to level for
   peak comparison) applies the inverse of the same record, with the clamped
   residual inverted explicitly. Records frozen into fingerprinted evidence at
   issuance; issued forecasts are never rewritten.
3. **Rating conversion and reading corrections.** Where M5 corrected a manual
   reading, conversion and the diagnosis use the effective value; the raw is
   reported alongside.
4. **Recompute.** A change to a record past period triggers a derived-history
   recompute with one curve per interval and archive keyed by correction id
   (parent plan, Recompute). Ending a record also recomputes. A discharge-source
   switch is refused until a recompute completed.
5. **Activation.** `level_correction_active` is set by a lead after
   candidate preview, only when corrected evidence is persisted and verified;
   otherwise refused. Deactivation returns exactly to pre-activation behaviour.

Acceptance tests (in addition to the parent plan's list).
1. Station with no active record: byte-identical outputs to before for forecast,
   derive, provisional and inverse paths (golden test).
2. Active constant and linear records: corrected conversion equals manual
   composition of apply then rating on a known curve, in every enumerated site;
   a test fails if a new conversion site is added without being classified.
3. Round trip: apply then inverse returns the original stage within tolerance,
   including at the +-1 m clamp and above the checked range (hold at edge).
4. Training with CHWRR and converted values for the same day uses CHWRR; for a
   day with none uses converted, marked as such; no reader mixes sources.
5. A model's recorded `discharge_source` matches the data it was trained on.
6. Activation refused when evidence is not persisted; deactivation restores
   golden output.
7. Recompute after a past-period change updates stored derived rows and archives
   the old values; repeated corrections do not collide on the archive key.
8. A frozen pre-M6 evidence row still reads correctly.

## Risks

- Wrong correction silently shifts every forecast. Mitigation: per-station
  activation, preview with effect table, lead only, and the stability rule that
  makes "no correction" the common outcome.
- Small offsets (4 to 40 mm) sit inside sensor noise; applying them adds
  complexity for no gain. The design favours doing nothing until stable.
- CHWRR and converted discharge disagree on some days at station 450 (3 to 10 %
  high on about a fifth of days). Gap-filling with converted values can step at
  the boundary; mark and report it, do not blend.
- Provisional feed offset: results stay labelled until bindings are proven.
- 5-minute readings unchecked by QC: suggestions on them are labelled until the
  QC thresholds are decided.
- Sign-in security review is open: write routes remain disabled in shared
  deployments until it clears. Test-principal tests do not prove real sign-in.
- Migrations touch a live database (M5 table, M6 function and grant changes).
  Both need dump-copy up and down checks.
- Hindsight leakage (correction fitted and scored on one overlap) remains a
  named follow-up.

## Non-goals

Auto-apply without a person; second-person approval; correction in discharge
space; quadratic methods; drift alarms; skill flagging; correcting automatic
single readings; changing rating tables; production deployment.

## Questions for the owner

1. **Do we apply corrections at all for the two pilot stations?** The measured
   offsets are a few millimetres to four centimetres and move between periods.
   Recommendation: build the review screen and the "stable enough" check first,
   and switch live use on only for a station where the check passes.
2. **Should the system ever apply a correction on its own?** Recommendation: no.
   It suggests, a lead accepts. Revisit after a few months of suggestions.
3. **When CHWRR has no daily value, may training use discharge converted from
   level?** Recommendation: yes, only for those gaps, clearly marked, and never
   replacing a CHWRR value. This needs CHWRR daily data to become readable by
   training, which is currently blocked on purpose.
4. **What QC limits should apply to the 5-minute readings?** Until you decide,
   suggestions on them are labelled unchecked. Recommendation: reuse the 10-minute
   limits scaled by the shorter interval.
5. **May leads correct a single manual reading during testing, and who may
   enter readings?** Recommendation: leads correct, any hydrologist with a
   station grant enters, every change is recorded and visible.
6. **Is it acceptable that screen writes stay off in shared deployments until
   the sign-in security review is done?** Recommendation: yes; the operator
   command stays the only way to write meanwhile.
7. **Is the offset between the automatic sensor and the rating's zero known
   for the pilot stations?** Until it is proven, all results stay marked
   provisional. Recommendation: ask DHM, as already planned.
