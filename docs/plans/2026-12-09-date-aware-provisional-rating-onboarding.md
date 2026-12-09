---
status: READY
ready_scope: Selection register, dated admission and selection, and forecast/hindcast gap-fill implementation behind explicit opt-in. Training integration and staging activation remain gated by source-policy alignment and the milestone checks.
created: 2026-12-09
ready_set: Independent review approved with specific changes; those changes are reflected below.
---

# Date-aware provisional rating-table onboarding and updates

## Outcome

Onboard and activate rating-table deliveries for an existing gauge through the
DHM import and provisional conversion paths. When newly retained water level
covers an interval that lacks usable runoff at the requested resolution,
derive discharge using the rating curve applicable to the reading. An approved
earlier curve can supply preliminary runoff when no approved curve covers the
date. Forecasting and training can both use it to fill gaps. Each consumer
retains its preliminary status and provenance.

This is a deployment-independent selection and reconciliation contract. The
existing DHM importer is the first delivery adapter. Chisapani and Devghat are
the initial staging acceptance gauges, with a separate generic-gauge test.

## Owner decisions

Confirmed on 9 December 2026.

- Fill gaps at the same resolution. Usable runoff that already covers a
  requested interval takes precedence. Compare physical interval, grid and
  declared aggregation, including the support of a delivered daily value.
  A daily value covers a daily interval and does not satisfy a request for
  subdaily runoff. Daily assembly uses one source for a physical period,
  following existing runoff precedence.
- Forecasting and training can both fill gaps with eligible preliminary
  runoff. For training, the source chosen for the gauge remains the primary
  preference among eligible accepted values. A preliminary value fills only a
  gap after usable accepted runoff has been resolved.
- Prefer an approved curve covering the measurement time. If none covers it,
  use the newest eligible approved earlier curve. There is no fixed age limit.
  Eligibility requires a compatible station, level series, unit and datum
  reference. A curve with a future effective start cannot fill an earlier gap.
- Use an explicit backfill to adopt a better curve or approved level correction
  for already retained readings. Retain prior conversions and forecast
  evidence. Normal ingest can derive runoff for newly retained readings,
  including late arrivals that leave a gap. Activation alone does not trigger
  a retrospective scan or rewrite.

## Reuse and integration

- Keep the parser, validation, checksums and immutable originals from
  `import_dhm_delivery ratings-only`. Add one versioned, append-only
  selection register under the existing provider and model scope. Each
  activation identifies the tenant, gauge and level series, delivery, curve
  and exact compatible reference evidence, effective interval, approval time,
  and any supersession or withdrawal. Use the existing station-scoped
  import and approval authority. Reuse original files and curve links.
- Adoption is opt-in per gauge. The current importer and reader take the
  newest file for the whole gauge. Before admitting a newer file for an
  opted-in gauge, record a baseline from its current effective delivery
  and exact binding, switch its consumers to the activation register, and
  verify eligible results and held windows against the pre-cutover path.
  Seed knowledge dates from existing approval evidence. Leave earlier
  approvals unknown where evidence is absent and preserve existing frozen
  lineage. Materialize validated blocks for each delivery selected for
  onboarding, including relevant older files. An admitted file or block
  stays a candidate until an explicit activation passes its reference and
  scope checks. The selector ignores candidates. The existing path remains
  the default for gauges outside the opt-in. An audited, explicit activation
  can restore the prior applicable selections without deleting the delivery
  or its conversions.
- Run normal conversion after native capture and existing observation QC.
  Use the same resolver in bounded reconciliation for live input and
  historical replay. Select the curve by physical measurement time before
  aggregating converted readings on the declared grid, including periods
  that cross a rating boundary. Independently aggregate and qualify accepted
  runoff and preliminary runoff against the requested interval and support.
  Pick accepted runoff first and choose one source for each whole period.
  Feed accepted targets into the hindcast merge. The current provisional
  hindcast replacement drops that column. Training uses the same period
  choice after target qualification and aggregation per source. Covered
  periods do not require a preliminary rating lookup. An unresolved fallback
  holds its affected gap while independently accepted runoff stays eligible.
- Keep measurement time and knowledge time independent. Normalize each
  delivery's dates according to the gauge or source timezone and use
  half-open intervals. DHM inclusive end dates become next midnight in Nepal.
  Strict as-of requests use only source versions, deliveries, selection
  approvals and withdrawals, references and corrections known by their
  cutoff. Keep source registration, file admission, selection approval and
  database conversion recording time distinct. Read the one stored result
  that matches the resolved source version and as-used evidence, with a
  recording time at or before the cutoff. A late conversion enters the
  knowledge set at its actual recording time. A revised replay uses the
  existing explicit cutoff and evaluation identity.
- Among approved curves covering the reading, respect explicit dated
  supersession in the overlap. If no curve covers the reading, rank eligible
  earlier curves by latest effective start, using explicit approved precedence
  for ties. Hold unresolved ties and dates before the first eligible curve.
  Eligibility requires the native delivery link and an exact reference for
  that curve, including an owner-approved provisional reference where
  applicable. A superseded curve stays eligible outside the superseding
  scope while its approval remains valid. A withdrawn or invalid curve is
  ineligible for fallback at cutoffs that know about the withdrawal. An
  activated selection with a failed proof holds its scope. A compatible
  approved earlier curve outside its validity can supply preliminary
  runoff. Preserve the existing provisional QC and out-of-range checks.
- Store each conversion with its source capture, actual rating file and curve,
  effective selection and reference, optional correction version, and
  preliminary reason. Use the existing provisional rating channel and data-use
  lineage. An expired fallback, an explicitly preliminary curve, or an assumed
  reference carries preliminary status. Preserve source QC and the bounds of
  the preliminary contribution through the converter, runoff readback and
  forecast lineage. An enabled forecast accepts preliminary runoff that meets
  its existing input and QC checks. An aggregate crossing a curve boundary
  records each contributing selection and is preliminary if any selected
  contribution is preliminary.
- Reuse the gap-fill selection in the training target reader. Pin source
  policy, input knowledge cutoff and the selected preliminary evidence in the
  training snapshot or artifact provenance. Report the preliminary interval
  count and date coverage per gauge. Use the existing authorized accepted
  runoff path for the primary source, including CHWRR runoff already admitted
  there. The protected CHWRR comparison table remains a diagnostic reference.
  Consume preliminary results through an explicitly opted-in, tenant-scoped
  reader. Preserve ordinary QC and API access rules, earlier artifacts and
  input snapshots. Report which training windows a backfill changed.
- Resolve the date schedule and applicable releases once per bounded window.
  Use the existing unique fingerprint and conflict handling for retries.
  Include source version, selection, reference and applicable correction
  evidence for new rows while preserving legacy fingerprints. An approval
  or correction change can create a new result through an explicit audited
  backfill. Bound that backfill by gauge, date range and batches of readings.
  Preserve accepted runoff and issued forecasts. Normal ingest checks only its
  bounded ingestion and reconciliation windows regardless of curve age.
  See issue #759 for reconciliation runtime.

## Bias-correction handoff

The 9 December coordination turn used a read-only fork of the supplied
`obs-bias-corr` session. Record the seam here and cross-reference
[Level correction](2026-12-09-level-correction-alignment.md) when Stage 2
is reviewed.

This plan owns the dated curve and exact-reference resolver. The resolver
returns the selected curve's own reference offset. The bias-correction plan owns
applying an approved measurement-time correction in that reference frame,
before interpolation, and the corresponding frozen history reader changes.
Apply the proof offset once, then the correction residual. Record the
correction in its own top-level lineage field, outside the guarded native
source snapshot. Keep correction identity, effective dates and approval time
in the as-used evidence. Stage 2 owns the guard for stacking a residual
with a nonzero proof offset and the correction's fitted-range behavior.
Preserve the rating converter's existing provisional out-of-range policy.
A gauge with no applicable approved correction can continue through its
provisional reference. A configured correction that cannot be resolved
follows the correction path's explicit visible hold behavior.

The source-precedence decision in the current level-correction Stage 2 plan
uses one discharge series per station with no fallback. The owner confirmed
same-resolution preliminary gap filling for both forecasting and training.
The coordination response agreed to align Decision 8 and M5 with the shared
selector. The station training preference determines the primary accepted
source. Both consumers fill only the gaps left by usable accepted runoff.
Record the agreed amendments to the correction plan's Decision 8 and M5
before enabling shared gap filling. Keep the per-gauge gap-fill opt-in
disabled until that gate and the source-coverage preview pass. Pin the
effective source policy used for the preview with the resulting snapshot.
Live forecasts freeze eligibility at issue time. Training freezes its input
cutoff and records correction fit windows so overlap is visible in later
evaluation.
A backfill reports affected training windows and leaves retraining explicit.

Stage 1 stores correction records and supports diagnosis. This MVP qualifies
rating selection and preliminary conversion on the existing reference frame.
The correction application and its staging acceptance belong to the separately
reviewed Stage 2 track. The bias-correction owner consumes the dated resolver
and owns the correction-aware schema and frozen history reader updates.

## Milestones and exit checks

1. **Selection register and safe cutover.** Add the versioned approval
   register and initialize the baseline for scoped gauges from their current
   effective delivery and binding. Use an explicit per-gauge reader opt-in.
   Match pre-change readback and holds. On a running staging profile, admit
   both an older file and a newer file as candidates and verify neither
   changes the selected curve.
2. **Dated admission and selection.** Extend the existing importer to
   materialize approved blocks across delivered files. Select by
   measurement time and cutoff, with exact reference binding. Test overlap
   and dated supersession, withdrawal, an expired fallback, a reading before
   the first curve, a future curve, an unresolved tie, an invalid activated
   block, missing or mismatched reference, and a legacy binding at an
   unaffected gauge. Exercise the Nepal-local inclusive end date, a non-Nepal
   timezone and a boundary crossing with mixed preliminary contributions.
3. **Gap fill, preliminary evidence and backfill.** Use one period selector
   for live forecast and hindcast. Test accepted daily discharge against
   preliminary subdaily inputs, insufficient support, and a period where
   both sources have partial data. Verify held gaps, forecast eligibility
   and provenance, idempotent concurrent retries, and a bounded explicit
   historical backfill that preserves prior results. Test strict as-of
   selection before and after approval, late arrivals and frozen forecast
   reads. Check that ordinary readers and manual or current threshold
   references do not change when an archive is activated. Verify the
   forecast history readers with both legacy and new lineage.
4. **Training gap fill.** Reuse the period selector and scoped preliminary
   reader. Test accepted and missing intervals at a frozen input cutoff,
   source preference and flagged coverage. Reproduce a snapshot after a
   later rating update. Confirm ordinary QC and the protected CHWRR
   comparison table remain outside this input path. Enable training gap
   fill only after the Decision 8 and M5 amendments and the reviewed
   source-coverage preview.
5. **Staging forecasting acceptance.** Admit the five validated December
   blocks for Chisapani and Devghat after the safe cutover. Preview the
   effective curves before, within and after their coverage. Include a 2026
   date where the fallback could change. Confirm approvals, exact references
   and preliminary labels before activation. Verify runoff, live forecasts
   and bounded hindcast readback. Include regressions for an unaffected gauge
   and the existing Swiss path.
6. **Staging training acceptance.** Verify a bounded training input snapshot
   with accepted and preliminary intervals and replay it at its frozen
   cutoff. Record coverage and provenance before enabling the training opt-in.

```json
{
  "phases": [
    {"id": "source-policy-alignment", "depends_on": []},
    {"id": "selection-register-and-baseline", "depends_on": []},
    {"id": "dated-admission-and-selection", "depends_on": ["selection-register-and-baseline"]},
    {"id": "forecast-and-hindcast-gap-fill", "depends_on": ["dated-admission-and-selection"]},
    {"id": "training-gap-fill", "depends_on": ["forecast-and-hindcast-gap-fill", "source-policy-alignment"]},
    {"id": "staging-forecasting-acceptance", "depends_on": ["forecast-and-hindcast-gap-fill", "source-policy-alignment"]},
    {"id": "staging-training-acceptance", "depends_on": ["training-gap-fill", "staging-forecasting-acceptance"]}
  ]
}
```
