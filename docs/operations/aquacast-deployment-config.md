# Deploy an AquaCast model configuration

Keep the approved model YAML with the checkpoint in operator-controlled
storage. The [illustrative YAML](../../config/examples/aquacast-cmal.example.yaml)
shows the file format. Use the checkpoint provider's approved inference
definition and verify its SHA-256 independently. Keep the source training
configuration as separate provenance when it differs.

1. Copy the [example overlay](../../config/examples/aquacast-deployment.example.toml)
   to private storage. Set the installed AquaCast model ID, the absolute YAML
   path as seen by the process, and the approved SHA-256.
2. Mount the YAML read-only in each worker that forecasts, hindcasts, trains,
   onboards, or imports that model. Give operator commands that inspect the
   model access to the same configuration. Use `SAPPHIRE_CONFIG_OVERLAY` to
   select the private TOML with the normal application config chain.
3. From each affected worker environment, discover the model and verify its
   ID and hash. For example, run the following inside the worker.

   ```bash
   python - <<'PY'
   from sapphire_flow.services.model_registry import discover_models
   from sapphire_flow.types.ids import ModelId

   model = discover_models()[ModelId("cmal_small")]
   print(model.config_hash)
   print(model.deployment_runtime)
   PY
   ```

4. Verify the active artifact's recorded serving config digest. For legacy
   imports use their import provenance digest. Reconcile other legacy
   artifacts only when original evidence identifies their exact config.
   Record the independent evidence, artifact ID, checkpoint SHA-256 and
   operator in the deployment change record. Set the empty binding in an
   authorized database transaction scoped to that artifact and checksum.
   Keep the prior worker if the binding cannot be established.

The last TOML document declaring `[aquacast_models]` replaces the whole
section. List every AquaCast model that this worker should discover. An
empty section selects none. During the rollout, a worker with no section
continues using the packaged files. Install the AquaCast extra in workers
that explicitly select these models.

The optional `runtime` table supports `device`, inference `batch_size` and
inference `num_workers`. Unspecified values preserve the model/runtime
defaults. Keep both the YAML digest and effective settings in the deployment
record. The model declaration supplies the scientific contract, including
time step, grid, lookback, target and features.

## Nepal Engression evaluation

Select `aquacast_models.engression_nepal` in the private overlay and use the
approved static-encoder inference YAML. This model requires an Engression head
and native trajectories. Discovery checks the retained count against the
deployment's `min_operational_ensemble_size` and ForecastInterface's floor
of eight. The adapter preserves the trajectories as forecast members.

The November 2026 static-encoder export retains 10 members. For the isolated
pilot, set the top-level `min_operational_ensemble_size = 10` in the disposable
evaluation profile. Follow the [checkpoint import guide](model-artifact-import-runbook.md)
and verify the emitted member count before import. Use a separate database and
artifact directory for bounded recent-period evaluation.

## Staging parity and rollback

Start with the exact currently used `cmal_small` YAML. Run the packaged
configuration and the mounted configuration on the same image against the
same checkpoint, issued inputs and seed. Use a disposable database and
outputs. Turn off alerts and publication. Compare the input declaration,
effective device and loader settings, successful members, forecast times,
grid metadata, quantiles and values. Repeat on the corresponding worker
image for each in-use model.

Inventory all scheduled and manual readers and writers for the shared
model and station or group. Freeze artifact replacement for the full period
when packaged and external readers share that scope, including writes from
imports, training and manual promotion. The cutover check rejects a different
config digest while a packaged reader can still reach the scope. Before
resuming, verify the active artifact ID and serving digest on each worker.
Rollback restores the previous worker image, configuration revision and
matching active checkpoint together. Record the parity runs and rehearsal
before removing the packaged fallback in a later release.

## Retain the configuration

Keep exact YAML bytes in the private deployment archive by SHA-256. For a
deployment using protected forecast preservation, provision each verified
copy at `<protected-target>/model-configs/<sha256>.yaml` in the restricted
host backup volume before running forecasts. Give the host backup operator
access to these copies and keep the protected volume off application mounts.
Backups verify every external configuration referenced by the forecast
evidence and record the archive digests in a version 3 manifest.

For a replay with the original mount removed, retrieve the YAML by digest
from that archive, verify it, and use the effective resource settings from
the forecast snapshot with the recorded image and artifact.
