# Bounded Nepal skill evaluation

This slice adds ordinary-discharge evaluation windows and an opt-in persistence
baseline. It does not launch backfills, convert water levels, activate assignments
or claim that stored evaluation windows are independent of model training.
Provisional evaluation requests currently fail closed pending retained hindcast
purpose and rating lineage. Never put provisional values into ordinary observations.

## Persistence on the SE-CMAL grid

`persistence_daily_grid` implements the existing FI protocol with past discharge
only. The SAP adapter receives an explicit output horizon; it does not manufacture
future weather or change FI. Default discovery excludes this evaluation-only
model, so station onboarding and the operational fallback remain unchanged.
Artifact import and hindcast resolution explicitly include evaluation models.

The last complete daily mean must have a known availability time no later than
issue. The output is fifteen daily START-labelled periods at 18:00 UTC. At a
midnight issue their signed leads are -6, 18, ..., 330 hours. Compare the fourteen
complete future periods (18 through330); retain the -6-hour straddling period as a
separate result. Do not shift its timestamp or count it as a complete future day.

P50 is the last complete discharge mean. The seven quantiles retain the existing
persistence heuristic: `last + abs(last) * spread * (step+1) * (2*q-1)`, default
spread0.05, constrained to0..1/13.5 to prevent negative discharge across the
fifteen-day horizon (floating-point undershoot is clamped to zero). This is **uncalibrated uncertainty**, not fitted predictive spread.
The immutable artifact records spread, grid, schema and configuration hash.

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
object injection is required. The model declares15 outputs and one-day lookback.
SE-CMAL uses the same flow with its existing model/artifact, group scope where
applicable,365-day lookback and15 outputs. Start with a short eligible batch;
inspect failures and measured disk growth before extending dates.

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

Migration0100 adds nullable identities without relabelling old rows. Distinct
windows remain distinct current generations. Downgrade refuses after bounded
scores/diagrams exist; do not discard evidence to force rollback.

## Next slice: provisional native evidence

Reuse `NativeRatingInputs.read_window`, `PgRatingDerivedStore` reconciliation and
`merge_rating_days` for exact18:00 aggregation. Existing strict-as-of behavior
remains unchanged. Retrospective revised-rating evaluation must retain original
observation availability separately from later conversion/curve knowledge, store
input purpose and immutable lineage on hindcasts, and bind reference fingerprints
to the generation manifest. Never rewrite `recorded_at` to make old inputs usable.
The approved604.5 binding supports a bounded modern canary; it does not authorize
extending historical custody to2020 or imply a full365-day SE-CMAL lookback.
