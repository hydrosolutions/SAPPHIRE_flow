---
status: READY
created: 2026-12-06
title: Load AquaCast model configuration from the deployment
---

# Load AquaCast model configuration from the deployment

Publish an illustrative CMAL YAML and a deployment overlay example. Operators
provide the exact configuration for the checkpoint they serve. The same
application image can run different approved model definitions and worker
settings on different deployments.

## Starting point and scope

Baseline is `origin/main` at `e545d6702`. The public
[Science & models page](../site/science-models.html#aquacast-cmal) labels the
`cmal_small` link as an example. It still links to the same YAML loaded by
`AquacastShim`. Four AquaCast entry points load packaged YAML. The November
Nepal static encoder already distinguishes the source training config from its
approved inference YAML. Its import procedure expects the digest of the latter.

This supersedes the packaging decision in [Plan 152 D1](152-aquacast-pooled-model-integration.md#open-items-design-forks-for-the-owner)
once the migration is complete. Keep the existing model IDs, entry points,
assignment and promotion rules, forecast grids and ForecastInterface contract.
Built-in models and the synthetic deployment smoke test retain their ordinary
configuration paths. Registering new model IDs without a code change, changing
model science, and migrating other model families are separate work.

## Decisions

- **Selection.** Use `[aquacast_models.<model_id>]` in the existing operator
  TOML chain (`SAPPHIRE_CONFIG` and `SAPPHIRE_CONFIG_OVERLAY`). Each entry
  supplies a `config_path` and its approved `config_sha256`. Paths are
  absolute in the process reading the file, including the worker's container
  path. The last input declaring this section replaces the entire section,
  including when empty. Other sections retain their current merge semantics.
  Keep the repository base free of entries so deployment overlays own
  selection. During the transition, section absence keeps packaged discovery.
  Section presence disables that fallback. After removal, absence enables
  no AquaCast models.
- **Definition and runtime settings.** The exact, approved YAML bytes define
  the feature contract and are versioned with the checkpoint. When an approved
  inference YAML differs from the training YAML, keep both identities. Allow
  explicit runtime resource settings under the model entry. Start with device,
  inference batch size and inference loader workers. Apply device overrides
  at the AquaCast model constructor and use its inference fields for the two
  loader settings. Without overrides preserve the pinned runtime's existing
  behavior, including automatic device choice. Validate supported devices and
  integer ranges. Keep the training loader workaround and existing fine-tuning
  strategy policy during migration. Retain the digest and effective settings
  on the model instance, including the actual resolved inference device.
  Validate and parse one byte snapshot and derive the digest from those bytes.
- **Checkpoint compatibility.** Keep the importer's independent expected
  digest and artifact-byte verification. Bind each newly written AquaCast
  artifact to the SHA-256 of its serving model definition in the artifact
  metadata transaction. A nullable digest on the artifact record is sufficient
  for new writes. For an existing import, use its recorded import config
  digest if the new field is null. If both are present they must agree. For
  other legacy artifacts with no verified pairing, require source evidence
  for that particular artifact before migrating its deployment. Where the
  inventory identifies such an artifact and the evidence exists, reconcile
  that artifact's empty binding with an auditable one-time write. Never
  overwrite an established binding. The current file or the donor's digest
  alone cannot establish the pairing. Keep the old image and verified files
  for rollback.
- **Replay.** Retain the exact approved YAML in the operator's private
  deployment archive, addressed by SHA-256. Forecast evidence records that
  digest and the effective resource settings alongside artifact and image
  identity. Keep private YAML, mount paths and credentials outside the database,
  public outputs and logs. Deployments under the protected preservation gate
  must verify the archived bytes as part of backup and restore before that
  gate can consider external-config forecasts complete.

## Tasks

### Phase 1 — Ship opt-in support

### T1 — Resolve and validate deployment files at discovery

- **Outcome.** Forecast, hindcast, model import, onboarding, training and their
  operator readiness commands discover the same configuration for a given
  overlay before planning inputs.
- **Scope.** Reuse the shared TOML loader and resolve files at the registry/shim
  construction boundary. Commands with an explicit config path, including
  `operator_daily_retry`, pass the resolved model selection to discovery
  from the same read. Validate registered AquaCast IDs, readable regular
  files, digests, model-parser results and runtime fields. Raise a configuration
  error for explicitly enabled models that cannot load, including a missing
  AquaCast extra. A run explicitly requesting an omitted model fails before
  execution. An automatically selected assignment for an omitted model records
  a model configuration failure and follows the existing fallback policy.
  Readiness reports the omission for that assignment. Scope checks to the
  job's tenant and model selection so an isolated Nepal job can omit models
  served by other jobs. Keep file selection administrator-owned and outside
  Prefect run parameters and the public API.
- **Verification.** Extend `test_model_discovery_fi.py`,
  `test_aquacast_shim.py` and `test_operator_daily_retry.py` for distinct
  overlays on one image, a later empty section clearing an earlier selection,
  invalid YAML and digests, a missing optional dependency and an explicit
  config path winning over the environment. Prove an overlay replacement
  cannot inherit an old model's digest or runtime overrides. Mutate a file
  after binding and verify the loaded model and recorded hash stay paired.
  Cover station and group assignments in the forecast flow. In
  particular, group discovery must surface an active assignment for an omitted
  model even though it currently queries only discovered model IDs. Verify a
  job explicitly selecting a different model leaves that unrelated assignment
  alone.
- **Pre-change.** An overlay pointing `cmal_small` to another valid YAML
  cannot alter its declaration. A digest computed after construction can
  reflect different bytes from those parsed by the model.

### T2 — Enforce the configuration binding at artifact use

- **Outcome.** A mounted definition can only use an artifact with a verified
  pairing.
- **Scope.** Add the nullable digest via an additive migration. Carry it through
  import and every AquaCast cold-training and retraining artifact write,
  including onboarding and fine-tuning. Retain the artifact checksum and current
  audit, promotion, candidate and warm-start semantics. For artifacts loaded by
  ID or as active artifacts, check the binding in the same verified-load path
  before deserialization. Cover station and group forecasts, including frozen
  artifacts, the ordinary hindcast flow, warm-start donors, fine-tuning
  evaluation's direct candidate/donor loads and station onboarding's direct
  hindcast load. Fine-tuning and onboarding pass decoded artifacts onward, so
  checking the downstream hindcast flow alone cannot cover those callers.
  Scope the new refusal to external configurations in the transition release.
  Preserve source training provenance independently of the serving digest.
  Require a matching approved definition if training parameters change the
  serving contract.
- **Verification.** Exercise `test_model_import.py`,
  `test_model_import_atomicity.py`, `test_run_group_forecast.py`,
  `test_run_hindcast.py`, `test_train_models.py` and
  `test_train_models_warm_start_pg.py` for new and legacy pairings, cross-model
  artifact IDs, a post-import YAML swap, missing legacy provenance and
  transactional writes. Verify mismatches are refused before decode in
  `test_fine_tuning_evaluation.py` and `tests/unit/services/test_onboarding.py`.
- **Pre-change.** Import checks the digest and certain warm-start paths check
  it again. The ordinary group forecast's active-artifact read lacks a YAML
  pairing check.

### T3 — Preserve and verify the external configuration for replay

- **Outcome.** An operator can reproduce a forecast using verified configuration
  bytes even after the original deployment mount is removed.
- **Scope.** Record the bound YAML digest and non-path effective resource
  settings through `forecast_evidence.py`, including selected contributors
  for combined forecasts. Keep model paths out of configuration dumps and
  diagnostics. Stage exact bytes before deployment in the private archive.
  For protected deployments, extend the existing backup manifest and restore
  checks to verify the referenced configs on the protected target by digest.
  Update backup candidate selection and the effective preservation assessment
  so config-backed forecasts require that proof. Verify legacy evidence and
  backup manifests under their current rules. Reuse the existing host backup
  boundary and storage.
- **Verification.** Run `test_forecast_evidence.py` and
  `test_protected_evidence_backup.py`, plus the existing backup worker and
  preservation assessment tests. Restore and rehash the archived bytes with
  the runtime mount removed, then rerun a fixed prediction. Cover combined
  contributors, full-group Nepal snapshot limits, and missing or corrupted
  archived bytes that block effective preservation even with a valid image
  and checkpoint. Check persisted evidence and diagnostics for private file
  paths or YAML content.
- **Pre-change.** Snapshots record the config digest but lack effective
  runtime settings. The existing backup can retain the packaged YAML
  through the image, but it has no proof for an external file.

### T4 — Document provisioning and publish examples

- **Outcome.** Operators can provision and preflight the deployment. Public
  readers have a clearly labelled example.
- **Scope.** Add illustrative AquaCast YAML and a placeholder TOML overlay under
  `config/examples/`. Update the science page, model onboarding and import
  runbooks, config reference and relevant deployment and evidence docs.
  Document the independent digest source, how to mount each file read-only for
  its actual consumers, and preflight from the same runtime as the job. Extend
  an existing readiness entry point if needed. Provision through private
  Compose overlays. Report any uncovered model or mount checks as pending in
  generic deployment-profile evidence.
- **Verification.** Validate the example with the pinned parser where
  applicable. Check the public link and verify the example is free of real
  host paths, credentials and checkpoint assets. Render the pilot Compose
  recipe and verify each worker's mount, file readability, selection and digest
  in its own environment. Run base and AquaCast image smoke tests and the full
  suite after the final code change before merge.
- **Pre-change.** The public link leads to packaged runtime YAML. The existing
  fine-tuning example covers training requests and cannot select this YAML.

### Phase 2 — Qualify existing deployments

### T5 — Stage byte-for-byte parity and record rollback

- **Outcome.** Staging proves that moving the YAML changes only how the model
  is provisioned.
- **Scope.** Inventory scheduled and operator readers and artifact writers,
  image and pool identities, artifact IDs and recorded hashes for the four
  AquaCast registrations. Start with `cmal_small` in an isolated staging job
  using the current YAML byte-for-byte, current checkpoint and equivalent
  runtime settings. Use a disposable database and forecast outputs with alerts
  and publication disabled. Qualify the November Nepal model separately with
  its approved inference YAML, matching runtime and isolated work pool.
  Qualify any other in-use registrations and preserve the files for inactive
  ones before removing the packaged copies.
  Unknown pairing blocks that model's migration. While packaged and external
  readers share a model/station-or-group scope, use the packaged digest and
  freeze artifact replacement for that scope throughout the overlap. Check
  import, training and manual promotion routes in the writer inventory. The operator's
  cutover preflight blocks a changed-digest replacement until all readers and
  writers for that scope are migrated, or until the replacement is isolated
  from the old workers. Recheck the active artifact and mounts before cutover.
  Production activation remains the owner's decision.
- **Verification.** Run both routes with matching image/dependencies, fixed
  seed, artifact, issued inputs and options. Compare config digest, effective
  device and settings, input declaration, successful members, issue and valid
  times, time-grid metadata, quantiles and forecast values. Rehearse mixed
  readers on a shared staging database. Verify cutover checks refuse a
  changed-digest replacement
  while a packaged reader remains. Roll back image, configuration and
  active checkpoint as a set. Verify the restored job selects the recorded
  matching checkpoint ID before resuming. Record staging run IDs and the
  parity evidence.
- **Pre-change.** Use the packaged path to establish the parity baseline.

### Phase 3 — Remove packaged operational YAML

### T6 — Remove the transition fallback

- **Outcome.** AquaCast discovery requires explicit deployment selection.
- **Scope.** Open a separate cleanup PR after affected deployments have
  migrated with owner approval and verified rollback materials. Remove
  packaged operational YAML and fallback lookup. Retain dedicated synthetic
  tests and public examples. Update resource tests, CI discovery smoke, build
  checks and remaining documentation references. Keep approved files and
  prior images in controlled storage for rollback and replay.
- **Verification.** Inspect the built wheel and image for operational YAML,
  verify a mountless base install and an explicitly mounted AquaCast worker,
  and rerun the full suite after the final code change before merge.
- **Pre-change.** Phase 1 retains packaged discovery for processes that omit
  the AquaCast section.

One implementer owns the plan on a clean branch based on current `main`. Hold
code for independent patch review and owner PR approval. The orchestrator
sequences staging and cleanup. Production activation and merge require the owner.

Use the [touchpoint maps](../touchpoint-maps.md) for ForecastInterface/model
execution, forecast selection, training and deployment. Check the pinned
ForecastInterface protocol before editing the adapter and the security,
orchestration and CI/CD standards before changing worker wiring.

```json
{
  "phases": [
    {"id": "support", "tasks": ["T1", "T2", "T3", "T4"], "parallel": false},
    {"id": "qualification", "tasks": ["T5"], "depends_on": ["support"]},
    {"id": "cleanup", "tasks": ["T6"], "depends_on": ["qualification"]}
  ]
}
```
