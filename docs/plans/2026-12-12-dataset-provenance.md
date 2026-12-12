---
status: READY
ready_scope: M-A1 and M-A2 only (per-timestamp source frame, sidecar, delivered_data_provider setting). M-B, M-C-api and M-D are NOT READY. READY set by orchestrator 2026-12-12 after two independent Claude reviews, edits applied.
created: 2026-12-12
parent: docs/plans/2026-12-10-level-correction-stage2.md
related: docs/plans/2026-12-09-level-correction-alignment.md
---

# Dataset provenance: every training and forecast value shows its source, correction and rating version

Name: this feature is `DatasetProvenance` / `value_source`. It is NOT `TrainingProvenance` (`types/enums.py:71`, KNOWN/UNKNOWN, a different concept on `model_artifacts.training_provenance`).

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

**Stored fields.** `observations.source`, `rating_curve_id` and `delivery_id` exist and are
written (`store/observation_store.py:166,353-354,1163-1164`);
`rating_curve_correction_version` exists (`db/metadata.py:645`, written by
`cli/load_station_observations.py:330`) but no live writer fills it with a real
correction, since corrections are not effective in live paths yet.

## Out of scope now (named later milestone)

**M-D (correction in training)**: reading corrected values and recording the
correction id/version per training value waits until corrections are effective in
live paths (level-correction M6b onward, M6c training source). Until then the
provenance frame's correction column is always empty and says so.
Also out: new stored observation columns, new tables, any change to what a model
receives, any change to which rows training selects (owner answer 3's gap-filler
selection belongs to M6c), a UI.

## How a CHWRR value is told from another (checked in code)

`ObservationSource` (`types/enums.py:280`) has only `MEASURED`, `RATING_CURVE_DERIVED`,
`COMPONENT_DERIVED`, `MANUAL_IMPORT`; none says "CHWRR". The CHWRR reference
discharge table (`reference_daily_discharge`, `db/metadata.py:4009`) is a separate
Stage 1 comparison table that training does not read. The delivered Nepal discharge
that training reads is written by `cli/import_dhm_delivery.py:376-378` as
`MANUAL_IMPORT` with `delivery_id` (e.g. `dhm-barkhk-2026-09-08`,
`types/dhm_delivery.py:3`). Other manual imports (`cli/load_station_observations.py`)
use the same enum value, so the enum alone cannot prove "from CHWRR". Therefore the
label is derived from `(source, delivery_id)`, with `delivery_id` carried verbatim so
a reader can check it. Owner decision 3 (below) settles the label.

Fixed mapping (`value_source`):

| `ObservationSource` | `delivery_id` | `value_source` |
|---|---|---|
| `RATING_CURVE_DERIVED` | any | `calculated_from_level` |
| `MANUAL_IMPORT` | set | `delivered`; display label = the deployment's provider name, default `delivered file` |
| `MANUAL_IMPORT` | null | `manual_import` |
| `MEASURED` | any | `measured_feed` |
| `COMPONENT_DERIVED` | any | `component_derived` |
| several distinct rows in one resampled step | any | `mixed` (plus the `sources` column listing the distinct values) |

## Design (minimum)

`DatasetProvenance` row (frozen dataclass, `types/`, pure mapping from
`Observation`): `value_source` (Literal above), `delivery_id`, `rating_curve_id`,
`rating_curve_version` (read with `RatingCurveStore.fetch_curve_by_id`,
`store/rating_curve_store.py:60`, batched once per distinct curve id; null when the
curve row is missing),
`correction_version` (nullable; always empty until M-D).

- **A. Training.** Add `target_provenance: pl.DataFrame | None = None` to
  `StationTrainingData` (`types/model.py:87`; keyword default, no constructor or
  model contract changes). Columns: `timestamp`, `value_source`, `delivery_id`,
  `sources`, `rating_curve_id`, `rating_curve_version`, `correction_version`. The A1
  frame is per station; a group's provenance is a dict of those frames keyed by
  station id. Built in
  `assemble_station_training_data` from the same `observations` list (:450) before
  `_observations_to_dataframe` (:425) drops the fields, resampled to the same grid;
  a step with several distinct sources is `mixed` (see table). `past_targets` is
  never changed and models never see the frame.
- **A2. Storage.** `model_artifact_store.py:52-106` writes only `<id>.bin` and a
  `model_artifacts` row (with sha256); there is no metadata JSON. Decision, no
  migration: a sidecar `<artifact_dir>/<model_id>/<artifact_id>.provenance.json`
  holding the frame as run-length periods plus its SHA-256 and per-`value_source` counts, written by
  the training service (`services/training.py:279` and `flows/train_models.py:415`,
  `flows/onboard_model.py:394`) AFTER `store_artifact` returns. Failure rule: the
  sidecar is best-effort and log-loud (a failed write never fails training; the
  artifact simply has no provenance, and the API says `unavailable`). A rollback
  leaves an orphan sidecar, which is harmless and ignored. Group training: ONE
  sidecar per artifact, a top-level object keyed by station id, each holding that
  station's frame rows.
- **B. Forecast observation inputs.** Insertion points in
  `services/operational_inputs.py`: the observation reads at :1342 (target
  parameters), :1408 and :1540 (`discharge` for rating merge and rejected-measured),
  :1653 (freshness reads, NOT consumed inputs, excluded); the lineage is built at
  :1946 (`input_lineage=rating_lineage`, so far rating-only). Call
  `snapshot_consumed_input` for each observation that reaches `past_targets` and put
  them in `ForecastInputLineage.snapshots`. ⚠️ `ForecastInputLineage.content` includes
  snapshots (`types/forecast_lineage.py:336`), so the digest changes.
  Decision: stored digests are never rewritten. `forecast_retry.py:96-98` compares
  `.fingerprint` (`types/forecast_lineage.py:352`), which is derived from `content`
  (:336), and `content` includes snapshots, only for `EXPIRED_RATING_TEST` rows. A
  re-run of a PRE-change stored row would therefore differ. Rule: when the stored
  lineage has no snapshots, the comparison rebuilds the RECOMPUTED lineage with
  `snapshots=()` before taking its fingerprint (the snapshot-free content of the
  stored side is what was stored); otherwise it compares as today. Group paths
  (`run_group_forecast.py:735/815/898/1015`) read the same lineage.
  Size bound: one snapshot per consumed observation (deduplicated by id), capped at
  400 per forecast (about 80,000 rows per cycle at 200 stations); measure at M-B.
- **C. API.** `ProvisionalMetadata` (`api/schemas.py:348-358`) gains new fields
  BESIDE the old ones (see Contract section: `rating_curves=[]` and `not_exposed`
  stay unchanged); `rating-input-history` days gain `value_source` and an
  optional `level_correction` object (id, method, version) from the frozen evidence
  key; observation snapshots from B appear as `consumed_observations`. Read-only,
  same reviewer/admin and station/tenant gate.

## Milestones

| M | In | Out |
|---|---|---|
| M-A1 | `DatasetProvenance`, mapping table, `target_provenance` per station in `assemble_station_training_data`, `mixed` rule, tests | Sidecar |
| M-A2 | Sidecar write in station and group training and onboarding (group = dict of per-station frames); counts and hash; Training touchpoint map | Corrected values |
| M-B | Red test (no snapshots today); wiring at the named points; cap; retry-compat rule; measurement | Weather snapshots, contributors |
| M-C-api | Schema, route, OpenAPI regeneration, contract bump (below), SQL check | Public/consumer roles |
| M-D (later) | Correction in training, correction version per value | Waits for level-correction M6b+/M6c |

Order: M-A1, M-A2, M-B in parallel; M-C-api after M-B.

## Tests

- A: frame aligns with `past_targets` (same rows, same order); each row of the
  mapping table; mixed step; **reproducibility: `past_targets`/`past_dynamic`/static
  frames and the serialised artifact bytes are byte-identical before and after the
  change for a fixed seed fixture**; sidecar hash stable on re-run; sidecar failure
  does not fail training; group sidecar keyed per station.
- B: one snapshot per consumed observation; same inputs give identical content; a
  changed value changes it; no `qc_read_token` fields; cap respected; **one
  test: a pre-change stored row (no snapshots) vs a recomputed lineage WITH snapshots
  gives `IDENTICAL`, not `INPUT_LINEAGE_DIFFERS`**; rating lineage fingerprint is
  unchanged when there are no snapshots (one line, group path).
- C: new fields present and `provenance_status` = `exposed`, old fields unchanged; unauthorised and cross-tenant callers keep 403/404;
  correction present vs `null`; OpenAPI drift and map-contract tests.
- Mutate the changed line in each milestone.

## Risks

- Lineage digest change (B) and retry behaviour: handled by the retry rule and tests.
- API contract: see below. Provenance exports (sidecar, history route) are gated
  reviewer/admin with station and tenant scope, like the provisional route.
- Lineage size and the history function's 5 s timeout: measure at 160/200 stations.
- Frame drift from the target frame: both built from the one `observations` list.
- Sidecar size: solved by storing run-length periods (consecutive steps with identical fields collapse into one `{start, end, ...}` entry; a gap or a field change splits one) instead of one row per timestamp. The in-memory per-timestamp frame stays; it is small for daily data, and a sub-daily, multi-year group frame (about 12M rows) is a follow-up if sub-daily training uses this.
- Honesty gap until M-D: correction column empty and stated so.
- Sidecar and artifact can disagree after manual file moves; the hash in the sidecar
  makes that detectable.
- Live forecast assembly (B): independent patch review; owner reads before deploy.

## Migration need

None for A, B, and the Python side of C. SQL: `forecast_rating_input_history` was
replaced in place by 0083/0095/0106/0108 (`0108_level_correction_evidence.py:9-13`
makes it validate the `level_correction` key and recompute the level; whether it
RETURNS the key must be read in the function body in M-C-api before coding). If it
does not, a replacement needs a NEW migration numbered 0110 or later (0109 is head),
following the 0108 pattern; resolve this first in M-C-api.

## Provider label setting

New optional field `delivered_data_provider: str | None = None` on the deployment
settings class beside `default_display_timezone` (`config/deployment.py:354`), set
in the host's deployment TOML like every other deployment setting (the Nepal host
sets `"CHWRR"`); add it to `_PREVIEW_FIELDS` in `config/deployment_profile.py:605`
(decided: yes, the label is operator-visible). Unset or blank means the
label `delivered file`. The label is resolved at display/export time from the
setting (not stored per row), always shown with `delivery_id`. Data from other
hydromets is never labelled CHWRR because the label comes only from the host's own
setting. Tests (`tests/unit/config/test_deployment.py` pattern): default is
`delivered file`; a configured value appears in the training sidecar and the API;
a TOML round-trip loads `"CHWRR"`; a field validator strips whitespace and maps blank
or whitespace-only to `None`, tested; a deployment without the setting never
yields "CHWRR".

## Contract and OpenAPI impact

Decision 4: ADDITIVE. `MAP_CONTRACT_VERSION` ("3.23", `api/map_contract.py:30`)
gets a minor bump. The old field `rating_provenance_status: "not_exposed"` and
`rating_curves: []` stay exactly as they are so existing readers keep working; new
fields sit beside them (`provenance_status: "exposed"`, `rating_provenance`: list of
`{curve_id, version, digest, days}`, `consumed_observations`). This replaces the
`api/schemas.py:356-357` Literal-change idea in design C. Regenerate
`docs/spec/api-v1-map.openapi.json` with `tools/generate_map_contract.py`, satisfy
`tools/check_map_contract_version.py`, and update the text at `map_contract.py:~560`.
The flow-map owner gets a notice only (a "Contract change" section in the PR
description and a linked GitHub issue), no coordination gate. No change to
ForecastInterface or model inputs.

## Owner decisions (4, all settled 2026-12-12)

1. Dataset provenance is shown on reviewer/admin routes only for now (the only
   roles that see provisional values).
2. The training sidecar is kept for the life of its artifact.
3. Delivered-file discharge is labelled with the deployment's configured provider
   name (`CHWRR` on the Nepal host); default `delivered file`; delivery id always
   shown beside it; other hydromets are never labelled CHWRR.
4. The API change is additive; no major bump; flow-map owner is notified only.

No open owner questions.
