---
status: READY
created: 2026-12-07
---

# Nepal threshold-event evaluation prerequisite

Before signing off Nepal's historical forecast comparison under
[#677](https://github.com/hydrosolutions/SAPPHIRE_flow/issues/677), evaluate
threshold exceedances for every onboarded model in scope. Use the same
scoring path for models onboarded later. The first rollout covers the 21
Nepal staging gauges and uses preliminary rating tables and retained
forecasts. The existing SE CMAL and daily-grid persistence cohorts,
2013–2019 at 20 gauges and 2012 at Barhbise (610), are ready starting points.
Use all qualified observations and compatible forecast records available
for each model.

## Starting point

- [#699](https://github.com/hydrosolutions/SAPPHIRE_flow/pull/699) supplies
  dated stage-equivalent event scoring, and
  [#690](https://github.com/hydrosolutions/SAPPHIRE_flow/pull/690) supplies
  preliminary forecast peak levels. The
  [paired hindcast comparison](2026-12-06-nepal-persistence-fallback.md)
  has published continuous scores for both models at all 21 gauges.
  Exact reviewer API reads returned all 42 model-and-gauge generations
  and the expected sample counts at every lead on 7 December.
  Catalogue discovery returned 13 of the 42 expected entries before the
  other requests reached the 12-second client timeout. The six older
  rating evidence records were readable. Diagram requests timed out.
  The skill service currently rejects a bounded evaluation with a rated
  threshold. The bounded reference contract and skill catalogue support
  discharge cohorts today.
- The staging inventory found six model IDs across active assignments and
  station artifacts. They include both Nepal static encoders, CMAL Small,
  climatology, daily-grid persistence and legacy persistence. Each needs
  its own forecast coverage and artifact check.
- On 7 December, staging had a reported stage threshold and at least one dated
  curve overlapping the evaluation window at each gauge. Gauges 439.7, 602,
  604.5 and 670 had warning levels only. Reference-assumption evidence exists
  in six earlier rated evaluations. Five yielded some SE CMAL event scores.
  At 684 both levels exceeded the range of the historical tables.
- The operator-supplied BARHKH `data/runoff` archive includes DHM daily
  discharge, water levels and rating tables from the September, October and
  December deliveries. The daily-discharge parser read files for all 21
  gauges, which together span 1962–2025. Gauge 439.7 has 25 complete raw
  calendar years within 1987–2019. These are file-coverage checks. The
  records still require station, source, period and QC qualification.

## 1. Inventory models and qualify the archive

Resolve exact model and artifact IDs from station and group assignments and
onboarded artifacts admitted for evaluation. Inventory their retained forecast
runs, observation sources, units, time grids and supported intervals. Include
missing forecast runs and incompatible observation periods in the coverage
report. Use this inventory on the initial rollout and for newly onboarded
models. Run event scoring as an opt-in evaluation attached to the
compute-skills step of `onboard_model_flow`, after ordinary skill has been
stored. A missing manifest, receipt or writable evaluation path produces
a coverage hold. Apply the existing ordinary-skill promotion rules.
For imported artifacts, use the operator hindcast-to-skill workflow once a
qualified run is available.

Partition long or cross-era runs into explicit compatible evaluation windows.
Supply the archive's boundary in the evaluation run. Keep the existing 2020
split for stored scores while older readers require it. Keep bounded runs and
account for all scoreable samples, including any eligible forecasts before 1970.
Include qualified gauge observations before 1970 in the five-year estimate.

Use every qualified observation from the operator-supplied runoff archive
and the retained observation store. Match exact gauge identity, units and
physical support, including the historical Nepal civil-day offset. Reconcile
admitted rows with the originals before adding any observations. Reuse the
DHM parser and daily QC rules for read-only qualification of additional
deliveries. Use the [October import path](../operations/nepal-discharge-onboarding.md)
for its supported delivery. For other files, verify data-use permission,
record the approved delivery and gauge scope, and use an authorized
restricted-data admission step if import is needed. Hold publication
for a cohort that depends on an unauthorized source.

Preserve delivery precedence, deduplicate exact overlaps and resolve
conflicts before scoring. Check supplemental observations for gauge
mapping, provenance and aggregation. Record delivery IDs, file digests
and gauge/source mappings in the evaluation evidence. Keep source paths
and original deliveries in the operator's private evidence.
Treat GloFAS and Google GRRR files as forecast or benchmark products when
admitted for evaluation. Reference observations come from qualified gauge data.

## 2. Qualify reported levels and the five-year threshold

Use each gauge's reported warning and danger levels where available. Freeze
the level source, retrieval date, gauge reference and preliminary rating
table with its validity interval. Use the table that covers both complete
forecast and observation periods. Reuse recorded reference approvals within
their stated scope and obtain verified alignment or explicit preliminary
approval for additional gauges. Record current reported levels as a
retrospective snapshot when historical effective dates are unknown.

Evaluate one clearly named **5-year runoff threshold** in discharge units
when a requested reported level is absent or falls beyond the available
rating table. Retain the reported-level status and any separately scored
reported levels. The inferred event has its own identity for this evaluation.

Use the empirical 80th percentile of annual maxima using
Weibull plotting positions. Derive the maxima from QC-passed daily mean
discharge with the matching daily support. Use the full qualified Nepal
calendar-year record, including eligible years that overlap scoring. Record
the overlap and label those results as retrospective evaluation with a threshold
estimated from the same record. A five-year return level has a 20% annual
exceedance probability for the chosen annual-maximum statistic.
[FHWA hydrology reference](https://www.fhwa.dot.gov/engineering/hydraulics/pubs/hif24007.pdf#page=101)
Freeze one value per gauge and discharge statistic with its units, estimator,
years, coverage rule, observation source and digest. Use the
[project's 20-year record guidance](../architecture-context.md#per-station-thresholds)
as the planning target and qualify high-flow coverage before admitting annual
maxima. Record the eligibility of each year before publication and hold any
estimate with insufficient usable evidence.

### Decisions recorded 7 December 2026

- The owner approved the five-year estimator and use of the full qualified
  observation record, aiming for 20 usable years and checking high-flow
  season coverage. Assess short records against that coverage rule.
- The owner approved clearly labelled preliminary common-zero assumptions
  gauge by gauge where the exact station, level source and rating table can
  be identified. Retain verified reference evidence where available.
- The owner approved a separately labelled five-year runoff evaluation
  where a reported level falls beyond the available rating table.
- Prepare staging results and a brief CHWRR discussion summary for the week
  of 21 December.

## 3. Score individual models and matched comparisons

Reuse the existing skill flow, rated-threshold evaluator and matched comparison
logic with explicit run and artifact selections. Use `PgHindcastStore` for
retained reanalysis and archived-weather hindcasts with their respective
forcing type and skill source. For past issued forecasts, reuse the bounded
forecast reads and publication evidence used by event review and keep their
original issue and operational source. Hold a source whose inputs or
provenance cannot be carried through the scorer. Use one qualified forecast
version per sample within each source. Retain artifact training dates and
report known overlap or unknown exposure.

For a model forecasting discharge, convert forecasts to stage equivalents
where the preliminary table supports it. Under a qualified monotone rating,
score the reported stage threshold at its discharge crossing using the
original forecast distribution. This preserves exceedance probabilities and
retains large flows without an in-range inverse. For a model forecasting
stage, use the reported level directly when the gauge reference and statistic
match. Apply the five-year discharge threshold to matching daily runoff
support, using a qualified conversion for a stage model when available.
Track stage averaged over a period and the stage equivalent of average
discharge as distinct statistics. Record a hold when support, datum or
conversion precludes scoring.

Score each model across all of its qualified samples. For model comparisons,
freeze one observation reference and event label per key. Use only the shared
station, issue, lead, valid period, threshold and reference keys for the models
being compared. Keep incompatible periods or
forecast sources distinct and use the shared subset
for the reference event rate in Brier skill. A short or incompatible run
still has its own evaluation where supported. Report observation gaps, curve
boundaries, unresolved probabilities and event and non-event counts by lead.
Verify equality of compared keys or their shared digest for each sample set.
Retain strict exceedance and the existing 0.5 probability cutoff. Use
resolved exceedance probabilities for Brier, Brier skill, reliability and
ROC. Use exact probabilities and any bounds that determine the same binary
decision at the cutoff for POD, FAR and CSI. Keep counts and digests for
these two sample sets. A deterministic forecast provides a binary decision
and uses 0 or 1 where a probability score is reported.

Reuse the existing score and diagram stores, generation evidence and scoped
reviewer APIs. Add typed inferred-discharge evidence to the existing
generation context and expose it through the reviewer API alongside the
existing dated-stage context. Add an explicit stage reference to the bounded
evaluation contract and parameter selection to the skill catalogue, scalar
and diagram reads. Retain discharge defaults and the same reviewer scope.
Verify active and rollback readers before enabling the new writer.

Publish each comparison's model generations and common sample and threshold
evidence atomically. Give full-record and matched results distinct stored and
reader-visible evaluation identities, even when their window bounds agree.
Keep continuous scores visible and include threshold evidence and scoring
scope in recomputation identity. Follow the existing
[rated scoring compatibility and publication checks](../operations/rated-threshold-skills.md).

## 4. Verify staging and close the prerequisite

Dry-run gauge 447 for the reported-level case and one warning-only gauge
with qualified runoff history for the inferred event. Include SE CMAL,
daily-grid persistence and another onboarded model in the pilot. Test that
onboarding a compatible artifact with a new model ID discovers it, scores it,
and exposes the results through the reviewer API. Exercise a native stage
model from input through bounded API readback. Check that missing event
inputs or writer-off mode preserve ordinary skill and its gate, and that
each archived forecast retains its source on publication.

Exercise long and cross-era runs with no silent sample loss, different issue
calendars, resolution and period labels, equal-count but different matched
samples, unknown probability tails, rating changes, out-of-range thresholds,
missing levels, an exact five-year estimate on a known series, incomplete
years, traceable overlap between fit and evaluation records, distinct
readback of full-record and matched results for the same dates, no events,
and atomic rollback on comparison failure. Publish the qualified staging
pilot and verify the score, diagram and generation-context reads.

The staging orchestrator runs reviewer API readback directly for the pilot
and fleet. Check catalogue discovery and use exact station, model, artifact
and evaluation selectors. Reconcile the returned generation IDs, metric
rows, event counts, diagrams and threshold context with the published
receipt. Record timeouts and unexpected empty results as unverified until
resolved.

Then process all onboarded models on the 21 gauges. Retain a receipt per
gauge, model artifact, event and lead with the threshold basis, window, run and
generation IDs, counts, undefined metrics, and successful API readback or the
exact hold. For comparisons include all selected model identities and the shared
sample digest. Report each model's defined lead grid, including the straddling
−6-hour period where applicable. Sign-off requires API readback for every
eligible model and event and for the selected matched comparisons. Record
when selected runs have no common samples and obtain owner disposition for
that and other coverage holds.

### Staging pilot, 7 December 2026

- The admitted daily discharge archive yielded at least 20 complete,
  QC-passed and nonconflicting Nepal calendar years for every gauge. Private
  supplemental deliveries still need reconciliation against the admitted record.
- Retained declared discharge hindcasts cover 21 gauges each for the November
  SE CMAL and daily-grid persistence. Climatology, CMAL Small and legacy
  persistence have retained runs without declared periods at five, six and
  five gauges respectively. No ordinary hindcasts were found for the other
  static encoder. Hold the legacy runs for physical-period qualification.
- The read-only pilot used two models across 15 leads at three gauges. At the
  18-hour lead, the reported warning at 447 had 2,552 matched decisions and
  28 observed exceedances. Numeric probabilities were available for 18 cases
  for both models. At 439.7 the five-year estimate used 25 complete years and
  the 18-hour comparison saw one observed exceedance. At 684 the estimate
  used 23 complete years and the 18-hour comparison saw zero exceedances.
  Those event counts limit conclusions about high-threshold forecast skill.
- The bounded rated scorer is dry-run only until full-record and matched
  evaluations have distinct publication identities. The pilot wrote no
  generation. Staging readback of new threshold scores follows publication.
- The [run-file preview](../operations/rated-threshold-skills.md#run-a-threshold-preview-from-a-run-file)
  takes the station, hindcast versions, dates, observation source and timing
  from operator inputs and stored source metadata. It uses the station's time
  zone by default and accepts a different calendar for an archive.

```json
{"phases":[{"id":"inventory-models-and-archive","depends_on":[]},{"id":"qualify-thresholds","depends_on":["inventory-models-and-archive"]},{"id":"model-event-scores","depends_on":["qualify-thresholds"]},{"id":"staging-pilot","depends_on":["model-event-scores"]},{"id":"check-models-at-21-gauges","depends_on":["staging-pilot"]},{"id":"nepal-evaluation-sign-off","depends_on":["check-models-at-21-gauges"]}]}
```
