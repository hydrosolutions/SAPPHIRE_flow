---
status: READY
created: 2026-12-06
---

# Nepal persistence fallback and matched SE CMAL skill

Use the existing FI model `persistence_daily_grid` as the first fallback for
discharge on the same 21 CHWRR/DHM gauges as SE CMAL on Nepal staging. Run it
without weather inputs on SE CMAL's daily issue and output grid. Evaluate the
same persistence artifact used for forecasting against SE CMAL on common
historical samples. Keep climatology available where configured for occasions
when the preceding day's discharge is unavailable.

## Verified starting point

The staging API inventory was checked on 6 December 2026.

| Scope | Existing evidence |
|---|---|
| SE CMAL (`cmal_nepal_static_encoder_20261123`) | Daily assignments on 21 gauges. The skill catalog reports 2013–2019 for 20 gauges and 2012 for Barhbise (610), all on the daily 18:00 UTC start-labelled grid. |
| Grid-matched persistence | One imported artifact and one provisional skill evaluation at Turkeghat (604.5), 11–26 November 2026. No operational assignments and no matching historical skill generations in the catalog. |
| Legacy persistence (`persistence_fallback`) | Five daily assignments and five historical skill sets on a different grid. No standard forecast rows since 1 November at those five gauges. |
| Recent measured discharge | The reviewer API returned no measured discharge records across the 21 gauges in its preceding 30-day window. Station-specific live rating support and arrival times still need to be confirmed with the staging operator. |

The catalog gives evaluation bounds, not the complete set of successful issue
times or reference samples. Match the retained hindcast run and exact issue
keys at each gauge before scoring. The 2012 Barhbise window is a separate
cohort. The Turkeghat rating evaluation is a separate cohort as well.

The current release excludes the matched model from normal discovery.
`run_forecast_cycle` permits only group models in the rating-input cycle and
skips station dispatch there. Historical imports and the hindcast flow already
support the matched model. Assigning its artifact alone cannot enable it live.
The declared-grid input assembler also requires selected group weather, and
the current rating lineage records a weather cycle. A weather-free fallback
needs explicit support at those boundaries as well as station dispatch.

## Operational fallback

1. Reuse the existing FI model, artifact format and output grid. Admit it only
   for the intended deployment through the existing model-selection and
   assignment path. Provision a station-scoped artifact and daily assignment at
   each of the 21 gauges, including gauges with onboarding status where policy
   explicitly admits that station and model. Keep SE CMAL ahead of persistence,
   and persistence ahead of climatology where available. Preserve fallback-tier
   exclusion from forecast combination and the existing no-alert classification.
   Check that fallback recognition does not auto-assign this Nepal model in
   other deployments. Supersede the legacy Nepal assignments only after the
   replacement is verified. Retain their historical evidence.
2. Use an explicitly selected persistence-only invocation of the existing
   forecast flow at the same nominal 00:00 UTC issue. Branch after scoped
   store and rating setup and before weather processing. Reuse singleton
   station assembly, prediction, QC, rejection capture and forecast writes
   with a weather-disabled runner configuration. The existing group weather
   checks stay in force. Store RUNOFF_ONLY with no weather cycle and permit
   null weather-cycle lineage on the declared-period rating format. Keep
   existing lineage hashes and the database purpose guard intact.
3. Reuse existing rating reconciliation for a uniquely authorized
   station/model binding. Its provisional estimate represents observations
   available by issue from the closed prior period and retains the
   `partial_daily_support` warning. The live measured-discharge path requires
   a qualified source grid and recorded availability, neither of which is
   currently established. Leave gauges without an eligible provisional input
   explicitly unavailable. Preserve station, tenant and onboarding admission,
   report per-gauge failures and keep existing climatology available.
4. In a representative test, exercise rating-derived discharge,
   late and missing inputs, a weather outage, restricted output visibility, and
   fallback selection with SE CMAL both present and unavailable. Verify the
   expected 00:00 UTC issue and 18:00 UTC daily period starts, including the
   straddling output. Verify that fallback publication, retries and partial
   runs preserve identities and keep protected inputs and outputs scoped.
   Verify reviewer-dashboard selection across both authorized forecast
   purposes. Assignment priority and the standard-only evaluation API alone
   cannot make that selection.

## Historical comparison

1. Take a read-only inventory of the 21 existing SE CMAL run IDs, artifact IDs,
   exact issues, period metadata, approved observation sources, and available
   prior daily observations. Derive a station manifest with the actual window
   boundaries and eligible sample counts. Use the 2013–2019 and 2012 cohorts
   above as the starting windows. Reuse retained SE CMAL hindcasts with valid
   provenance, matching usable issue and valid periods. Keep the documented
   historical DHM time mapping and recorded availability policy (use explicitly
   labelled retrospective closure only where qualified for the archive).
2. Use the deployed import and hindcast flows to run grid-matched persistence
   with explicit station, artifact, run, period, source and availability
   identities. Start with one short historical pilot, measure missing inputs
   and storage growth, then run bounded batches without delaying scheduled
   forecasts. Reuse the same artifact configuration for live forecasting and
   scoring. Keep provisional rating trials separate from historical discharge.
3. Compute skill on identical gauge, issue, valid period, lead and reference
   keys. Use a bounded operator invocation and the existing single-model skill
   and publication paths. Resolve both runs and freeze the qualifying common
   issue/valid support and QC-passed reference values before scoring. Check
   paired counts and retain the shared sample digest with both generations.
   Exercise mismatched issues and valid leads, including disjoint dates with
   equal counts. Report the 14 complete future daily periods (18–330 hours at
   the 00:00 UTC issue), and report the −6-hour straddling period separately.
   Publish supported metrics and diagrams through the existing scoped API.
   Leave missing or undefined results explicit and keep existing independent
   generations available. Explain retrospective knowledge and known SE CMAL
   training exposure in the comparison.

## Completion evidence and sequence

Historical forecast evaluation sign-off also requires the
[Nepal threshold-event evaluation prerequisite](2026-12-07-nepal-threshold-event-prerequisite.md).

Deliver one 21-gauge receipt with assignment priority, latest scheduled issue
and input purpose or reason for absence, the two historical run IDs, common
window and paired counts by lead, and the skill generation IDs and API readback.
An assignment without fresh eligible discharge is incomplete operational
coverage. A completed job without paired score rows is incomplete evaluation.

An independent Codex reviewer identified the weather-setup, scope, provenance
and pairing gates above. They are incorporated in this revision. Historical
qualification can proceed independently of live promotion. Changes to
operational dispatch require independent patch review and owner merge. The
designated staging coordinator owns rollout and live batch execution. Verify
focused tests, lint, typing and the final full suite under the repo workflow.
Roll back by restoring the prior staging configuration and assignments if the
staged operational pilot fails. Retain artifacts and evaluation evidence.

```json
{"phases":[{"id":"review","depends_on":[]},{"id":"historical-pilot","depends_on":["review"]},{"id":"operational-support","depends_on":["review"]},{"id":"paired-backfill-and-skill","depends_on":["historical-pilot"]},{"id":"staging-activation","depends_on":["operational-support"]},{"id":"check-21-gauge-coverage","depends_on":["paired-backfill-and-skill","staging-activation"]}]}
```
