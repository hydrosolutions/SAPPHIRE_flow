---
status: DRAFT
created: 2026-12-12
parent: docs/plans/2026-12-10-level-correction-stage2.md
related: docs/plans/2026-12-09-level-correction-alignment.md
---

# Dataset provenance: every training and forecast value shows its source, correction and rating version

Design only. Owner requirement (2026-12-11, Stage 2 owner answers 3 and 4): the
training and forecast datasets are fully transparent. For each value: its SOURCE
(CHWRR discharge or calculated from level), the CORRECTION used, and the RATING
VERSION. MVP: proportionate review, no production deployment, defer hardening.

## Current state (verified on origin/main e99784f08, 2026-12-12)

**Forecast path, rating-derived values: frozen, but not shown.**
- `services/rating_derived.py:235-257` builds the per-value evidence (source
  observation, curve snapshot, reference, feed, warnings) and, when a correction
  applied, adds `EVIDENCE_KEY` (`level_correction`, `types/level_correction.py`)
  via `frozen_correction.to_evidence()`. The curve version rides in the curve
  snapshot. Today the correction branch is inactive in live paths (M6a groundwork).
- `api/provisional_forecasts.py:143-144` hard-codes `rating_curves: []` and
  `rating_provenance_status: "not_exposed"`; `api/schemas.py:356-357` types them as
  `max_length=0` and `Literal["not_exposed"]`; `api/map_contract.py:560` and the
  committed `docs/spec/api-v1-map.openapi.json` (~11559) document that.
- `GET /api/v1/forecasts/{id}/rating-input-history` (`api/forecast_rating_history.py`,
  `services/forecast_rating_history.py:114`, SQL function `forecast_rating_input_history`)
  already returns per-day curve id and digest, counts and warnings, but no
  `level_correction` block and no per-value source.

**Forecast path, observation-sourced inputs: not frozen.**
- `snapshot_consumed_input` (`types/forecast_lineage.py:162-190`) has NO caller in
  `src/` (only tests: `tests/unit/types/test_forecast_lineage_errors.py`,
  `tests/unit/services/test_forecast_data_use_retry.py`). The only construction of
  `ForecastInputLineage` in `src/` is `services/rating_inputs.py:581`, and it sets
  `rating_input` only; `snapshots` stays `()`. So a forecast that reads measured
  observations (`past_targets`) stores no record of which rows (source, curve id,
  correction version) it read. The snapshot boundary
  (`_ObservationSnapshotBoundary`, :60-75) already carries `source`,
  `rating_curve_id`, `rating_curve_correction_version`.

**Training path: all three dropped.**
- `services/training_data.py:450-456` fetches the target with
  `qc_status=QC_PASSED` and no source filter. `_observations_to_dataframe`
  (`:425-427`) keeps only `timestamp` and `value`; `:562-565` resamples that frame.
  `Observation` (`types/observation.py:63-70`) carries `source`, `rating_curve_id`,
  `rating_curve_correction_version`, all discarded here.
- `StationTrainingData` (`types/model.py:87-94`) has no place for provenance; the
  artifact lineage tables (`store/model_artifact_lineage.py`, basin versions only)
  record no data provenance. Models must not see extra columns (FI contract), so
  provenance travels beside the frame, never inside `past_targets`.

**Stored fields.** `observations.source` and `rating_curve_id` exist and are
written (`store/observation_store.py:166,353-354,1163-1164`);
`rating_curve_correction_version` exists (`db/metadata.py:645`, written by
`cli/load_station_observations.py:330`) but no live writer fills it with a real
correction, since corrections are not effective in live paths yet.

## Out of scope now (named later milestone)

**M-C (correction in training)**: reading corrected values and recording the
correction id/version per training value waits until corrections are effective in
live paths (level-correction M6b onward, M6c training source). Until then the
provenance frame's correction column is always empty and says so.
Also out: new stored observation columns, new tables, any change to what a model
receives, any change to which rows training selects (owner answer 3's gap-filler
selection belongs to M6c), a UI.

## Design (minimum)

Define one value type, `ValueProvenance` (frozen dataclass, `types/`):
`source` (enum `ProvenanceSource`: `CHWRR_DISCHARGE`, `CALCULATED_FROM_LEVEL`,
`OTHER_MEASURED`, mapped from `ObservationSource`: `MANUAL_IMPORT` and `MEASURED` ->
CHWRR/measured as the deployment's data says; `RATING_CURVE_DERIVED` -> calculated;
`COMPONENT_DERIVED` -> other), `rating_curve_id`, `rating_curve_version` (looked up
from the curve id, so the version is human-readable, not only a UUID),
`correction_version` (nullable). One pure mapping function from `Observation` to it.

- **A. Training.** Add `target_provenance: pl.DataFrame | None` to
  `StationTrainingData` (default None, keyword, so every constructor and the model
  contract stay unchanged): columns `timestamp`, `source`, `rating_curve_id`,
  `rating_curve_version`, `correction_version`. Built in
  `assemble_station_training_data` from the same `observations` list before
  `_observations_to_dataframe` drops the fields, resampled to the same grid. When
  several rows fall in one resampled step with different sources, the step is
  labelled `MIXED` and lists the distinct values (never silently one of them).
  Carry it into a per-artifact export: a parquet next to the artifact
  (`<artifact_dir>/<model_id>/<artifact_id>.provenance.parquet`) plus a content
  SHA-256 and row counts per source recorded in the artifact's existing metadata
  JSON (no new column). Group training: one frame per station, same file.
- **B. Forecast observation inputs.** In the forecast-cycle assembly that reads
  `past_targets` from observations, call `snapshot_consumed_input` for each
  observation actually consumed and pass them as `ForecastInputLineage.snapshots`.
  First verify with a red test that no snapshots are stored today. If row volume is
  too large (lookback x ensemble stations), store snapshots only for the consumed
  window, deduplicated by observation id; the hash-only form is the fallback.
- **C. API.** Replace the fixed `not_exposed` with the stored facts, no new store:
  in `ProvisionalMetadata` (`api/schemas.py:348-358`) make `rating_curves` a list of
  `{curve_id, version, digest, days}` and `rating_provenance_status` the Literal
  `"exposed"`; extend `rating-input-history` days with `source` and an optional
  `level_correction` object (id, method, version) read from the frozen evidence key.
  Read-only; same reviewer/admin and station/tenant gate; observation snapshots
  from B appear on the same history route as a `consumed_observations` list.

## Milestones

| M | In | Out |
|---|---|---|
| M-A1 | `ValueProvenance`, mapping function, `target_provenance` built in `assemble_station_training_data`, resampling with MIXED rule, unit tests | Export file, group training |
| M-A2 | Provenance parquet + hash + per-source counts in artifact metadata for station and group training; docs in the Training touchpoint map | Corrected values |
| M-B | Red test showing empty snapshots; wire `snapshot_consumed_input` for consumed observations; size bound; retry/idempotence test (`test_forecast_data_use_retry.py` pattern) | Weather snapshots (already separate), group contributors |
| M-C-api | Schema, route, OpenAPI, map contract, committed `docs/spec/api-v1-map.openapi.json` regenerated, version gate | Public/consumer roles (stays reviewer/admin) |
| later: M-C-train | Correction in training, recording correction version per value | Waits for level-correction M6b+/M6c |

Order: M-A1, M-A2 and M-B in parallel; M-C-api after M-B (it reads B's snapshots).

## Tests

- A: frame keeps timestamp alignment with `past_targets` (same rows, same order);
  each `ObservationSource` maps as specified; mixed step is labelled MIXED; a model
  fixture receives an unchanged `past_targets` (columns identical to today);
  parquet hash is stable across re-runs; empty provenance when no observations.
- B: a forecast run stores one snapshot per consumed observation; re-running the
  same inputs yields identical snapshot content (canonical hash); a changed value
  changes it; snapshot omits `qc_read_token` and friends (existing contract).
- C: provisional detail returns curve list and `exposed`; an unauthorised caller
  and a cross-tenant caller get the existing 403/404; a correction in the evidence
  appears, none gives `null`; OpenAPI drift test and map-contract tests pass.
- Mutate the changed line in each milestone (memory: red-first must prove the fault).

## Risks

- API contract change: `rating_provenance_status` Literal changes and `rating_curves`
  stops being empty. Consumers pinned to `not_exposed` break; the map consumes the
  committed OpenAPI, so bump its version, regenerate, and tell the flow-map owner
  before merge. Provisional route is reviewer/admin only, which limits exposure.
- Forecast lineage size and SQL-function cost (`forecast_rating_input_history`, 5 s
  statement timeout in the reader): measure at 160/200 stations before M-C-api.
- Provenance frame drift from the target frame (different filters): build both from
  the one `observations` list; a test asserts equal timestamps.
- Mixed sources in one resampled step hides detail; the list form keeps it.
- Honesty gap until M-C-train: the correction column is empty and the export says
  "correction not applied in training", so a reader is not misled.
- Touches live forecast assembly (B): patch review by an independent reviewer; no
  deploy before the owner reads it.

## Migration need

None for A, B (lineage is JSON on existing rows) and the schema/route part of C.
Only if the SQL function `forecast_rating_input_history` must return the extra
`level_correction` field is a function replacement needed (one migration,
replace-in-place, no table change); check first whether the evidence JSON already
reaches it. Confirm in M-C-api before coding.

## Contract and OpenAPI impact

`ProvisionalMetadata` and the rating-input-history schema change (additive fields,
one Literal value replaced). Update `api/map_contract.py` text (~:560), regenerate
`docs/spec/api-v1-map.openapi.json`, bump the contract version gate, update
`docs/spec/` API notes and the Forecast lineage and Training touchpoint maps. No
change to ForecastInterface or model inputs.

## Questions for the owner

1. Should the calculated-versus-CHWRR label be shown on the public/consumer routes
   too, or only on reviewer/admin routes? Recommendation: reviewer/admin only now
   (the only roles that see provisional values); widen later on request.
2. How long must the training provenance export be kept? Recommendation: keep it for
   the life of the artifact, as it is small (one row per training step).
