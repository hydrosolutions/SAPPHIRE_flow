# Bounded Nepal skill evaluation

This supports bounded ordinary and provisional-discharge evaluations with an
opt-in persistence baseline. Implementing these paths does not launch backfills,
activate assignments or establish independence from model training. Provisional
values stay separate from ordinary observations and default operational skill.

## Persistence on the SE-CMAL grid

`persistence_daily_grid` implements the existing FI protocol with past discharge
only. The SAP adapter receives an explicit output horizon; it does not manufacture
future weather or change FI. Default discovery excludes this model from general
station onboarding. Artifact import, hindcast resolution and the explicit Nepal
persistence cycle include it.

The last complete daily mean must have a known availability time no later than
issue. The output is ten daily START-labelled periods at 18:00 UTC. At a
midnight issue their signed leads are −6, 18, …, 210 hours. Compare the nine
complete future periods (18 through 210 hours) and retain the −6-hour straddling
period separately. Do not shift its timestamp or count it as a complete future day.

P50 is the last complete discharge mean. The seven quantiles retain the existing
persistence heuristic: `last + abs(last) * spread * (step+1) * (2*q-1)`, default
spread 0.05. The artifact accepts the original spread range, 0 to 1/13.5,
and the model clamps negative floating-point undershoot to zero. This is
**uncalibrated uncertainty**. Existing artifacts are reusable because their
spread, grid, schema and configuration fingerprint stay the same.

## Nepal staging persistence fallback

Use the [21-gauge rollout plan](../plans/2026-12-06-nepal-persistence-fallback.md)
to reconcile stations and the existing SE CMAL runs. Import the same
`DailyPersistenceArtifact` configuration per station for hindcasts and live use.
Reuse an exact active artifact when present. Use the normal audited
`create_station_assignment` for each staging gauge with an active artifact,
daily cadence and priority 90. Keep the legacy persistence assignments until
the replacement has been verified.

Add `persistence_daily_grid` to the approved model IDs of each relevant existing
`provisional_ratings` binding. Verify tenant, station, feed and curve identity.
At a 00:00 UTC issue, the prior 18:00 UTC period starts 30 hours earlier, so the
reconciliation window must cover at least two days. Preserve the existing
station admission states and CMAL bindings. Record missing input scope or past
discharge per gauge. The MVP uses the available rating estimate for a closed
period and retains its partial-support warning and provisional access controls.

Run `forecast-cycle/forecast-cycle` with these parameters. Verify a bounded
staging run before enabling a separate daily schedule for this invocation.
Scheduled runs leave `cycle_time` unset and use the current midnight UTC issue.
Supply an explicitly UTC midnight timestamp for a manual replay.

```json
{"data_use":"provisional_rating","model_ids":["persistence_daily_grid"]}
```

This invocation starts without weather preparation and stores runoff-only
provenance. Forecasts require qualifying rating evidence recorded by issue.
Check the reviewer dashboard with both authorized forecast purposes and verify
selection of eligible same-issue persistence when SE CMAL is unavailable.
Report any gauge without qualifying inputs. If the pilot fails, disable the
persistence schedule and restore its opt-ins and assignments from the staging
receipt.

### Compare historical skill on common samples

Run `run_hindcast` for the persistence artifact over the station's existing SE
CMAL issue window with the qualified historical discharge catalogue and explicit
availability policy. Use 2013–2019 where qualified and the 2012 window at
Barhbise. Record each new hindcast run ID.

Invoke `compare_nepal_persistence_flow` in the deployed worker environment for
one gauge at a time. Pass both artifact/run IDs, the bounded ordinary evaluation
descriptor, the historical source catalogue, reference displacement and the
staging configuration path. The comparison keeps completed daily outputs on
common issue times, uses one QC-passed reference snapshot and publishes both
bounded generations with an audit receipt in one transaction. Retain the sample
digest, counts by signed lead and both generation IDs. Read scores back through
`skill-options` and `skill` before expanding beyond the pilot.

## Bounded operator path

Use the deployed worker environment, scoped operator identity and ordinary
artifact-import procedure. The following prepares bytes without writing a DB:

```python
import base64
from sapphire_flow.models.persistence_daily_grid import (
    DailyGridPersistenceModel, DailyPersistenceArtifact,
)

model = DailyGridPersistenceModel()
artifact_base64 = base64.b64encode(
    model.serialize_artifact(DailyPersistenceArtifact())
).decode()
expected_config_hash = model.config_hash
```

Pass those values to the existing `import_model_artifact_flow` with
`model_id="persistence_daily_grid"`, the selected `station_id`, `tenant_code`,
`operator`, and `training_provenance="unknown"`. Leave training dates absent;
record in `notes` that this baseline has no fitted parameters and uses the
uncalibrated spread above. The existing import registers the model and stores an
artifact; it does not create a station assignment. Retain the returned artifact ID.
No real import has been performed by this implementation.

Run the existing `run_hindcast_flow` with explicit `model_id`, `artifact_id`,
`station_id`, `period_start`, `period_end`, `time_step=timedelta(days=1)`, a retained
`hindcast_run_id`, qualified `source_periods` and `availability_policy`. No model
object injection is required. Persistence declares ten outputs and one-day lookback.
SE-CMAL uses the same flow with its existing model/artifact, group scope where
applicable,365-day lookback and15 outputs. Start with a short eligible batch;
inspect failures and measured disk growth before extending dates.

For a comparison matched to a shorter issued forecast, set
`forecast_horizon_steps` on the hindcast flow for models whose declared
contract permits the requested number of periods. Use a distinct run ID from
any wider replay. The Nepal SE CMAL and Engression 7 December staging issue
used ten periods starting at leads −6 through 210 hours. Request ten periods
for SE CMAL and Engression to match newly generated persistence hindcasts.
For already stored fifteen-period runs, use the same ten leads when presenting
a comparison against a ten-period model.
For the shortened Nepal Aquacast replay, set `issue_batch_size=1`. The
single-issue prediction path passed the ten-period contract on staging, while
the multi-issue mode failed the stored-output checks.
Keep the −6-hour straddling period distinct from the complete future periods.
Use the [threshold run-file preview](rated-threshold-skills.md#run-a-threshold-preview-from-a-run-file)
for matched event scores. The paired continuous-skill flow accepts matching
ten-period or matching fifteen-period SE CMAL and persistence runs.

For longer SE-CMAL runs, qualify all four retained weather variables plus the
entire lookback. Older radiation must be backfilled where absent. Do not advertise
pre2012 eligibility from precipitation/temperature coverage alone. Gauge-specific
source/reference gaps hold that gauge/date range, not already qualified runs.

Call `compute_skills_flow` for the retained run with the existing station/model/
artifact/parameter arguments and `enable_skill_generations=true`. For manual DHM
daily references, retain the existing explicit900-second displacement and source
catalogue; exact native-period references use zero displacement. Supply:

```json
{
  "evaluation_descriptor": {
    "start": "2013-01-01T00:00:00+00:00",
    "end": "2020-01-01T00:00:00+00:00",
    "reference": "ordinary_discharge",
    "input_purpose": "ordinary",
    "knowledge": "retrospective_closure",
    "support": "manual_daily_archive"
  }
}
```

Use a separate descriptor beginning2020-01-01 for modern ordinary observations.
The bounds are half-open and apply to the **whole physical reference interval**,
including the explicit displacement. A period crossing the era boundary is
excluded and counted in the selection log. Issue date does not determine era.
`strict_as_of` requires `recorded_only` hindcasts; `retrospective_closure` must
match that explicit hindcast policy. Full generation publication remains atomic.

## Readback and rollback

Reviewer/admin clients discover bounded results with
`skill-options?include_evaluations=true`. Copy `evaluation_context.evaluation_key`
and its descriptor from the selected artifact option. Read scalars using
`skill?model_id=...&artifact_id=...&evaluation_key=...&breakdown=overall` and pass
the same key to `skill-diagrams`. Explicit bounded results do not require an
operational assignment; station authorization and artifact scope still apply.
Omitting these selectors preserves existing reads and excludes bounded cohorts
from ordinary skill gates, weights and default operational consumers.

Migration0100 adds nullable identities without relabelling old rows. Ordinary SQL
rows carry null evaluation columns; canonical generation content omits those
absent fields to preserve pre-migration replay identities. Distinct
windows remain distinct current generations. Downgrade refuses after bounded
scores/diagrams exist; do not discard evidence to force rollback.

## Provisional native evaluation

Migration 0101 stores hindcast input purpose and immutable per-issue evidence,
plus the provisional evidence manifest on each published skill generation.
Ordinary hindcast reads and combined-skill consumers exclude provisional inputs.
Downgrade refuses while either provisional hindcasts or manifests remain.

Use the existing DHM ingestion/reconciliation flow to retain native captures and
rating-derived records first. Evaluation reads those records; it does not create
ordinary discharge observations or mark water levels QC-passed. The configured
`provisional_ratings` station/model binding must already authorize the model,
reference assumption, units and custody. Unknown or missing bindings, unreconciled
sources and unqualified source-version availability fail closed. Evaluation does
not extend legacy custody or approve another model automatically.

For the persistence comparison, explicitly include `persistence_daily_grid` in
that station binding's `model_ids`; operational assignment is unchanged. Reconcile
an already captured bounded interval with the existing flow parameters below,
using the selected station's UUID (not its DHM station code):

```python
from datetime import datetime
from sapphire_flow.flows.ingest_observations import ingest_observations_flow

ingest_observations_flow(
    rating_backfill_station_ids=["<authorized-station-uuid>"],
    rating_backfill_start=datetime.fromisoformat("2026-11-10T18:00:00+00:00"),
    rating_backfill_end=datetime.fromisoformat("2026-11-17T18:00:00+00:00"),
)
```

Run this only in the intended worker/operator environment with its configured
scoped bindings. It uses the existing QC/reconciliation rules and preserves
rejections; a successful conversion count alone does not prove historical input
availability. Historical ingestion parameters (`historical_tenant_code`,
`historical_station_ids`, `historical_start`, `historical_end`) belong to the same
existing flow and retain actual newly captured availability, not backdated dates.

Pass these additional serializable parameters to the existing
`run_hindcast_flow`, alongside its model/artifact/station (or group), bounded issue
range and source catalogue:

```json
{
  "input_purpose": "provisional_rating",
  "rating_knowledge": "retrospective_revised_rating",
  "rating_reconstruction_time": "2026-12-02T00:00:00+00:00",
  "availability_policy": "retrospective_closure"
}
```

The discharge source declaration uses `source="native_rating"`, the model's
exact daily 18:00 START period, zero displacement, and an evidence description
of the approved native binding. Weather declarations remain independently
qualified; provisional conversion does not relax weather availability. The
normal native reader and `merge_rating_days` provide sample-first aggregation.
Run bounds must fit the configured reconciliation window, and SE-CMAL still needs
its complete declared lookback. Persistence uses ten output periods on the same
grid, including the separately scored −6-hour straddling period and nine complete
future periods at leads 18 through 210 hours.

Source availability and rating knowledge are independent choices. The default
`recorded_only` uses the exact native capture's original `registered_at`; unknown
or later-acquired versions are unavailable to an earlier model issue. Explicit
`retrospective_closure` assumes the qualified historical sample period was
available at its physical close. This permits archive reconstruction even when
acquisition happened later. Evidence retains the original registration time
(or explicit unknown for already-approved bounded legacy custody), the separate
assumed availability, the policy, and the untouched conversion recording time.
It is a retrospective assumption, never a claim of operational as-of knowledge.
Both policies require the whole input period to close before issue and retain all
binding/reference/custody checks; closure does not qualify unknown provenance.

The independent `strict_as_of` rating-knowledge choice requires conversion by the
historical issue. `retrospective_revised_rating` permits a conversion up to the
explicit reconstruction time, which must cover the bounded run. Original sample,
capture and conversion timestamps are never rewritten. The immutable derived
record retains the curve snapshot/delivery knowledge. Existing operational
strict-as-of aggregation is unchanged. Hindcast evidence is retained in full;
scoring reads only its server-computed digest and policy/knowledge projection.

Call `compute_skills_flow` for the resulting run with an explicit reference cutoff
and the separate provisional descriptor:

```json
{
  "rating_reference_time": "2026-12-02T00:00:00+00:00",
  "evaluation_descriptor": {
    "start": "2026-11-10T18:00:00+00:00",
    "end": "2026-11-17T18:00:00+00:00",
    "reference": "provisional_rating_discharge",
    "input_purpose": "provisional_rating",
    "knowledge": "retrospective_revised_rating",
    "support": "native_period_aggregate",
    "source_availability": "retrospective_closure",
    "reference_knowledge": "strict_as_of",
    "reference_time": "2026-12-02T00:00:00+00:00"
  }
}
```

The reference is independently frozen as known at `reference_time`; this can
coexist with revised input-rating knowledge. Its cutoff must cover the entire
evaluation window. Both reference fields and source availability participate in
the evaluation key, and any separate flow cutoff argument must match. Changing
reference knowledge/cutoff cannot silently supersede another evaluation identity.

These are parameter examples, not a claim that this slice has complete hindcast
coverage. The reference reader aggregates native evidence directly; no ordinary
observation is fabricated. Reference and hindcast evidence fingerprints bind the
published generation identity, so a revised conversion cannot reuse an unchanged
score-generation identity merely because its numerical scores match. Whole-period
era selection and the existing API evaluation-key selectors apply identically.
Sparse native readings retain `partial_daily_support`; scores are provisional,
not calibrated or QC-approved truth. Missing reference periods reduce sample
counts and must be reviewed before scientific comparisons.

The existing 604.5 evidence supports investigating a bounded modern persistence
canary. It does not establish source availability for all issues, full 15-period
reference coverage, a 365-day SE-CMAL history, or custody back to 2020. Extend each
slice only after qualifying the actual retained captures, conversion records,
weather and approved binding. No deployment, conversion/backfill job or live
hindcast is triggered by these code changes.

## Coordinated staging rollout

Stop evaluation writers and old application readers, apply migration0101, then
start the new application/workers before enabling provisional jobs. Do not use a
rolling mixed-version deployment: old readers do not recognize hindcast purpose.
Ordinary defaults now exclude provisional headers/values in stores, event review,
legacy dashboard/station/forecast views and raw-table pages. Explicit bounded
skill access remains station/artifact authorized. This document does not execute
a deployment; owner/orchestrator deployment authority remains unchanged.

The existing CI dependency-security gate required the lock-only semver update
3.0.4→3.1.3. No dependency was added; FI and other package versions are unchanged.
Final validation must sync the lockfile before the full suite.
