# CI/CD and Deployment Standards

Host monitoring is provisioned separately from application containers. Follow
[`host-monitor.md`](../deployment/host-monitor.md) to build/install the approved
wheel with locked host-only dependencies and atomically switch its environment.
Run the installed-package smoke check before replacing scheduler registrations,
then verify a completed tick and the external dead-man signal. Never depend on
an editable checkout or dependency resolution during watchdog ticks.

> This document extends `docs/architecture-context.md`. It adds deployment implementation detail. For foundational decisions, see: tech stack (architecture-context.md § Tech stack), DB connection patterns (conventions.md § Database connection patterns), cold storage layout (architecture-context.md § Data retention and cold storage), backup plan (architecture-context.md § Backup and disaster recovery). This document does not redefine the tech stack, schema designs, or data flow definitions.
>
> **v0 simplifications**: See [`docs/v0-scope.md`](../v0-scope.md) § A3 (no PgBouncer), § A1 (no partitioning/DLQ), § A2 (no cold storage), § A6 (single work pool), § A10 (simple backup), § F (simplified Docker topology).

## CI action-pin updates

A reviewed action-pin change in `.github/workflows/ci.yml` must also refresh
`WORKFLOW_SHA256` in `tools/ci_attest.py`. While the temporary development-phase
release-target rule is on (see "Release identity tags and receipts"), the pin PR needs
no `RELEASE_TARGET` bump; with the rule off it must also advance `RELEASE_TARGET` by
one patch from the tested base. Dependabot does not update these repository-specific
metadata fields. Run the workflow-inventory and release-target tests before
pushing the correction; do not disable either check.

Source unit and integration matrix jobs pin Ubuntu 24.04, the supported runner
also used by private verification, after Ubuntu 26 package-mirror failures prevented
tests from starting. All shards, dependency checks and test gates remain enabled.
Other source CI jobs retain their existing runner selection.

## Private configuration preparation

Start with the [administrator quick-start](../deployment-quickstart.md) and
[profile reference](../deployment/profiles.md). The offline tool checks explicitly
selected desired configuration; it does not launch, migrate, inspect a live host,
retrieve credentials or replace host `.env`/Compose settings. Actual deployment manifests live outside the public repository. Generic examples
reuse neutral typed defaults; scientific inputs remain explicit and uncovered
policies remain pending. Preserve the complete ordered
file lists and follow the applicable host runbook for actual deployment.

The [private-profile rehearsal](../deployment/profile-rehearsal.md) preserves
existing recipes and persistent deployment procedures. Preview remains offline;
explicit runtime uses immutable preloaded images, fresh labelled storage and test
credentials, paused pools before init/workers, no host ports and internal networks.
Its finite transform is checked against the offline render. Hosted development
qualification runs in the Aquacast image-proof job after separately building the
default variant and preloading pinned infrastructure. Private build access absence
retains the existing degraded path and reports rehearsal qualification unperformed.
The 45-minute combined acceptance budget plus cleanup reserves has a 55-minute
step limit. Persistent installation qualification reuses the same images after
rehearsal, with a separate 45-minute test budget and 55-minute step limit; the job
allows 170 minutes including builds/scans and both cleanup reserves. This raises
the worst-case bound, without adding a second image build pipeline. Only
the allowlisted qualification summary is uploaded. The Aquacast Trivy database
cache lives under runner temporary storage so scanning does not dirty the checked
source used by rehearsal. No clean-source guard is bypassed. FULL source-CI attestation
requires every rehearsal preparation, execution and safe-upload step to succeed;
missing, skipped or failed qualification cannot produce FULL evidence. Workflow
changes refresh both the reviewed byte hash and mandatory producer inventory.

The persistent qualification uses `tests/integration/test_deployment_install.py`
with an explicit dedicated-daemon opt-in, random synthetic file deliveries and
private external profiles. It exercises install/verify/stop/start, retained DB and
volume markers, unchanged init, missing-file refusal, token revocation and injected
init failure. Its test-only cleanup rechecks daemon and installation/project labels;
the installer itself never removes data. Only the allowlisted summary is uploaded.
Both qualification and summary upload are mandatory for FULL attestation. The
[fixture runbook](../../tests/fixtures/deployment_installation/README.md) covers
hosted CI; separate release/host reboot evidence and its limits are recorded in
the [installer guide](../deployment/profile-installation.md).


## Docker Compose service topology

Single VM deployment. All services in one `docker-compose.yml`. Swiss v0 targets up to ~170 stations; architecture supports ~1000 stations across deployments.

### Services

| Service | Image | Depends on | Health check | Restart | Scope |
|---------|-------|-----------|-------------|---------|-------|
| `postgres` | `postgis/postgis:16-3.4` | — | `pg_isready -U sapphire` | `unless-stopped` | v0+v1 |
| `pgbouncer` | `pgbouncer/pgbouncer` | postgres (healthy) | `pg_isready -h localhost -p 6432` | `unless-stopped` | **v1** (§A3) |
| `prefect-server` | `prefecthq/prefect:3-python3.11` | postgres (healthy) | `curl -f http://localhost:4200/api/health` | `unless-stopped` | v0+v1 |
| `prefect-worker` | custom (**sapphire-flow-aquacast** — its OWN tag, built with `WITH_AQUACAST=1`; Plan 262 T2) | prefect-server (healthy), init (completed) | — | `unless-stopped` | **v0** (§A6) — the ONLY image carrying aquacast/torch |
| `prefect-worker-ingest` | custom (sapphire-flow) | prefect-server (healthy), init (completed) | — | `unless-stopped` | **v0b** (§A6) — dedicated `ingest` pool worker isolating `*/5` obs ingest from the shared `default` pool (Plan 098) |
| `prefect-worker-ops` | custom (sapphire-flow) | prefect-server, pgbouncer | — | `unless-stopped` | **v1** (§A6) |
| `prefect-worker-hindcast` | custom (sapphire-flow) | prefect-server, pgbouncer | — | `unless-stopped` | **v1** (§A6) |
| `prefect-worker-training` | custom (sapphire-flow) | prefect-server, pgbouncer | — | `unless-stopped` | **v1** (§A6) |
| `api` | custom (sapphire-flow) | postgres (v0) / pgbouncer (v1), prefect-server | `curl -f http://localhost:8000/api/v1/health` | `unless-stopped` | v0+v1 |
| `caddy` | `caddy:2` | api | TCP check on 443 | `unless-stopped` | v0+v1 |
| `init` | custom (sapphire-flow) | postgres (healthy) | — | `no` (one-shot) | v0+v1 |
| `operator` | sapphire-flow (same tag as `init`; defined ONLY in `docker-compose.operator.yml`, profile `operator`, so a plain `up` never starts it) | postgres (healthy) | — | `no` (`run --rm`) | **Plan 510** — DHM delivery import as `sapphire_operator`; § Operator role for delivery replacement |
| `dq-board` | sapphire-flow (same tag as `api`; defined ONLY in `docker-compose.dq-board.yml`, profile `dq-board`, so a plain `up` never starts it) | api (healthy) | `urlopen http://localhost:8001/` | `unless-stopped` | MVP staging — level-1 station status board; § Station status board |
| `keycloak` | `quay.io/keycloak/keycloak:26.8.2-5` (digest-pinned, rehearsed 2026-12-15, updated through Dependabot, rehearse on each bump; defined ONLY in `docker-compose.keycloak.yml`, no profile: present only when the overlay `-f` is given) | postgres (healthy), init (completed) | bash TCP check of `/health/ready` on management port 9000 | `unless-stopped` | MVP staging — local human sign-in; § Local human sign-in (Keycloak) |

### Custom image

One Dockerfile for `prefect-worker-ops`, `prefect-worker-hindcast`, `prefect-worker-training`, `api`, and `init`. Different entrypoints select the role. Base: digest-pinned `python:3.14.11-slim` in both stages; the `Dockerfile` is authoritative. Dependency constraints: `numcodecs>=0.16.1` is required for its linux/arm64 wheel (earlier versions fall back to sdist and fail). `exactextract` publishes no linux/arm64 wheel at any version, so the builder stage installs `build-essential`, `cmake`, and `libgeos-dev` to compile it from sdist; the runtime stage copies only `.venv` and remains slim (see Plan 056 D3). On Linux (x86_64 and arm64) `torch` and `torchvision` are locked CPU-only `+cpu` wheels from the explicit `pytorch-cpu` uv index (hash-pinned in `uv.lock`; see `security.md` § Supply chain); the image carries no CUDA packages.

### Named volumes

| Volume | Mount path | Used by | Purpose | Scope |
|--------|-----------|---------|---------|-------|
| `pgdata` | `/var/lib/postgresql/data` | postgres | PostgreSQL data directory | v0+v1 |
| `model_artifacts` | `/data/artifacts` | prefect-worker (rw) [v0], prefect-worker-ops (ro), prefect-worker-hindcast (ro), prefect-worker-training (rw), api (ro) | Trained model files | v0+v1 |
| `cold_storage` | `/data/cold` | prefect-worker-ops (rw), prefect-worker-hindcast (ro), api (ro) | Parquet archive | **v1** (§A2) |
| `nwp_grids` | `/data/nwp_grids` | prefect-worker (rw, v0) | NWP Zarr archive hot tier | v0+ |
| `bafu_forecast_archive` | `/data/bafu_forecasts` | prefect-worker (rw, v0) | Quarantined, evaluation-only archive for the `collect-bafu-forecasts` deployment (Plan 111 route-C) — permanent, forward-only, gated off by default | v0 |
| `bafu_observation_archive` | `/data/bafu_observations` | prefect-worker (rw, v0), prefect-worker-ingest (rw, v0) | Quarantined, evaluation-only archive for the `collect-bafu-observations` deployment (Plan 136), keyed on `(gauge_code, lindas_kind)` — permanent, forward-only, gated off by default. Plan 176 D5 moved the deployment's `work_pool_name` to `ingest`, so `prefect-worker-ingest` mounts it too | v0 |
| `backups` | `/data/backups` | prefect-worker (rw) | pg_dump backup files (§A10) | v0+v1 |
| `prefect_data` | `/data/prefect` | prefect-server | Prefect server state | v0+v1 |
| `caddy_data` | Caddy internal | caddy | TLS certificates, OCSP staples | v0+v1 |
| `caddy_config` | Caddy internal | caddy | Persisted Caddy configuration | v0+v1 |

tmpfs mount: `/tmp/sapphire_nwp` (size=4g) on prefect-worker — scratch space for NWP GRIB2-to-Zarr conversion.

Config bind mount: `./config.toml:/app/config.toml:ro` on `api` and both v0 workers (`prefect-worker`, `prefect-worker-ingest`); the three-worker phrasing refers to the v1 topology.

### Compose working directory — relative mounts are frozen at container-create time

**Every `docker compose` command must be run from the repo checkout** (`/Users/sapphire/SAPPHIRE_flow`
on the mac mini). Never from a staging copy, a scratch directory, or anywhere under `/tmp`.

Relative paths in a compose file — bind mounts (`./config.toml`) and file-based secrets
(`file: ./secrets/foo`) — are resolved against the **working directory of the command that created
the container**, and the resulting **absolute** path is baked into the container's config, alongside
the `com.docker.compose.project.working_dir` label. Nothing re-reads the compose file afterwards. A
container created from a directory that later disappears can never start again:

```
Exited (127)
failed to fulfil mount request: open /host_mnt/private/tmp/<dir>/secrets/<name>: no such file or directory
```

macOS cleans `/tmp`, which makes a staging-directory deploy a delayed-action failure: it works until
the next Docker or host restart, then fails permanently. Observed 2026-08-28 on the `sapphire-nepal`
stack, deployed from `/tmp/nepal-stage` eight days earlier.

**`docker compose up -d` does not repair it** — it reuses the existing container's frozen config and
fails identically. The stale container must be removed first (`docker rm -f <name>`; named volumes
are never touched by `docker rm`, so data survives), then recreated from the repo checkout.

Verify after any first deploy, and audit periodically:

```bash
docker ps -a --format '{{.Names}}' | while read -r c; do
  printf '%s\t%s\n' "$c" \
    "$(docker inspect "$c" --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}')"
done | grep -vE '\t/Users/|\t$'
```

Any row resolving under `/tmp` or `/private/tmp` is one restart away from the failure above.

Related: a `git pull` replaces the **inode** behind a single-file bind mount, so containers keep the
deleted file while the host copy looks correct — always restart the affected services after a pull.
Same root cause (bind mounts bind to a resolved path/inode, not to a name), different trigger.

### Dependency chain

```
postgres ──→ pgbouncer ──→ api ──→ caddy
    │                 ↗
    └──→ prefect-server ──→ prefect-worker-ops
                       ──→ prefect-worker-hindcast
                       ──→ prefect-worker-training

    init (one-shot, runs before workers/api)
```

> **v0 variant** (v0-scope.md §A3, §A6): No PgBouncer intermediary; `prefect-worker` (general `default` pool) plus `prefect-worker-ingest` (dedicated `ingest` pool, Plan 098) replace the three specialized workers. Both workers are init-gated one-shot dependents of `prefect-server`.
> ```
> postgres ──→ api ──→ caddy
>     │
>     └──→ prefect-server ──→ prefect-worker
>                        ──→ prefect-worker-ingest
>
>     init (one-shot, runs before workers/api)
> ```

All `depends_on` use `condition: service_healthy` where health checks are defined.

## Prefect work pool separation

> **v1-only** (v0-scope.md §A6): v0 now runs **two** work pools — the general `default` pool plus a dedicated `ingest` pool served by `prefect-worker-ingest` (a v0b obs-feed-isolation addition, Plan 098, that keeps the `*/5` observation ingest off the shared `default` pool). The three-pool ops/training/hindcast topology below still applies to v1.

Three work pools isolate workloads with different resource and concurrency profiles:

| Pool | Flows | Default concurrency | Container | Default resource limits |
|------|-------|---------------------|-----------|------------------------|
| `ops` | 1 (forecast cycle), 2 (obs ingest), 4 (watchdog), 11 (NWP recovery), backup (daily), DLQ drain (hourly) | 4 | `prefect-worker-ops` | `mem_limit: 4g, cpus: 2.0` |
| `hindcast` | 7 (hindcast), 8/10 (skill) | 4 | `prefect-worker-hindcast` | `mem_limit: 8g, cpus: 4.0` |
| `training` | 6/9 (training) | 1 | `prefect-worker-training` | `mem_limit: 8g, cpus: 4.0` |

All concurrency limits and container resource limits (`mem_limit`, `cpus` in `docker-compose.yml`) are deployment-configurable — the operator sizes them to the VM.

**Why three pools:**
- **`ops`**: Forecast pipelines for independent stations run in parallel within a cycle. Lightweight per task.
- **`hindcast`**: Hindcast steps (H.5) are parallelizable across station/model pairs (see architecture-context.md). Multiple hindcast runs can execute concurrently.
- **`training`**: Model training (T.3) is resource-intensive. Concurrency of 1 prevents parallel training from exhausting memory. After training completes, T.4–T.5 (hindcast + skill) are submitted to the `hindcast` pool.

Flow 1 (forecast cycle) has an additional per-flow concurrency limit of 1 — prevents two instances of the same cycle running simultaneously on Prefect restart.

## Database migration strategy

### Tool: Alembic

- Migration files in `alembic/versions/`
- Uses `DATABASE_URL_DIRECT` (bypasses PgBouncer — see conventions.md § Database connection patterns)
- Connection used only during migration, not at runtime

### First-boot sequence

Responsibilities are split across two stages:

**PostgreSQL container** (`docker-entrypoint-initdb.d/init-db.sh`, runs once on first `pgdata` volume creation):
- Creates the `sapphire` database and installs PostGIS (and v1-only pg_partman, pg_cron extensions)
- Creates the separate `prefect` database (`sapphire_prefect` stays the owner credential — Plan 147
  Slice D does not touch it, see § DB role bootstrap below)

> **v1-only** (v0-scope.md §A1): pg_partman and pg_cron extensions are not used in v0.

**`init` service** (runs before `api` and workers start, after PostgreSQL and Prefect Server are healthy):

1. Wait for PostgreSQL and Prefect Server health checks to pass (implicit via `depends_on`)
2. Run `alembic upgrade head` — creates all tables, indexes, constraints
3. Run `python -m sapphire_flow.cli.provision_tenants` (Plan 513) — creates the tenants the host's config
   declares as `[tenants.<code>]` (`name` only, never an id), idempotently, in ONE transaction and in sorted
   code order (`INSERT ... ON CONFLICT (code) DO NOTHING`, then a name check). An existing tenant keeps its id;
   the same code with a different name aborts the step and `init` (a rename is an owner action, SQL). It reads
   the base config and the overlays with plain `tomllib` (only the `tenants` tables; no `${...}` expansion), so
   `init` MUST have `SAPPHIRE_CONFIG` (base `init` sets it) — unset is a hard error; a config with no
   `[tenants]` is a no-op; the step logs the declared count on every run. Removing a declaration deletes
   nothing. Because `init` gates the whole stack, a bad declaration also blocks that host's workers and API.
4. Run `/app/docker/bootstrap-roles.sh` — idempotently creates/updates the scoped `sapphire_api` /
   `sapphire_worker` DB roles and their per-table grants (§ DB role bootstrap below, Plan 147 Slice D).
   Runs AFTER migrations (so grants cover every migrated table) and on EVERY `init` run, not just
   first boot — unlike `init-db.sh` above, which only fires on a fresh `pgdata` volume.
5. > **v1-only** (v0-scope.md §A1)
   Run `SELECT partman.run_maintenance_proc()` — creates initial partitions
6. Register Prefect deployments (`python -m sapphire_flow.cli.register_deployments`) — idempotent, updates existing deployments

`init` steps are idempotent — safe to rerun on container restart. Re-running `init` on an existing database is the expected path during upgrades (step 3 of the upgrade procedure) — this is also how an EXISTING (already-deployed) database picks up the Plan 147 Slice D role bootstrap: role creation does not depend on a fresh volume.

**Worker/API runtime** (happens at service startup, not during `init`):

- **Configuration loading** (`config.toml`):
  - **Deployment-level bootstrap** (danger levels, season definitions, skill interpretation schemes): only runs if `deployments` table is empty (first boot). Subsequent reruns skip this — deployment-level config is managed through the application after initial setup.
  - **Station and threshold config**: upsert semantics — new entries are added, existing entries are updated if the config has changed, entries present in the database but absent from `config.toml` are left untouched (never deleted).
- **Model entry-point scanning**: populates `models` table from `pyproject.toml` entry points at worker startup.

### Required mounts — artifact staging (Plan 307 T1)

🔴 **A deployment whose compose overlay does not bind a read-only artifact staging directory
CANNOT import a model artifact by path.** That is the portability contract, and it is the sentence
a new deployment is set up from.

| file | responsibility |
|---|---|
| `docker-compose.yml` (base) | declares the **name only** — `SAPPHIRE_INCOMING_DIR: /data/incoming` on `prefect-worker`. **No volume entry**: the base has no portable host path, exactly as with `/data/raw` since Plan 060. |
| each deployment's overlay | declares the **bind** — `<host dir>:/data/incoming:ro` on `prefect-worker`. The mac mini's is `/Users/sapphire/sapphire-incoming`; a Nepali deployment supplies its own. |

- **Read-only, and on `prefect-worker` only.** That is where `import-model-artifact` runs: the
  deployment declares no pool, so it lands on `default` (`cli/register_deployments.py`).
- **The staging directory is never created by the application.** `resolve_incoming_dir` resolves
  it without creating it, so a missing bind fails loudly at import time instead of being silently
  manufactured as an empty directory. *(Its fallback branch does create the other data
  subdirectories, as `resolve_data_dir` always has — the guarantee is about the staging directory
  specifically, not about the function being free of side effects.)*
- **Verify with BOTH files composed** — `docker compose -f docker-compose.yml -f
  docker-compose.macmini.yml config`. Checking the base alone asserts the absence of the very
  thing the overlay adds.
- The host directory is writable by anyone with a shell on the host, which is why an import by
  path also requires `expected_artifact_sha256`.

🔴 **Two deployment assumptions this mount carries. They are independent — neither remedy helps
the other — and a new deployment must satisfy both.** *(Added after a confirming review
2026-09-21 found them recorded in the plan and the code but missing here, where a deployment is
actually set up.)*

1. **Who may write to the staging directory.** Where that is the same account that owns the
   compose files, the secrets and the deploy — as on the mac mini — a hardlink into staging grants
   nothing that account lacks. ⚠️ **A deployment that lets a LESS privileged party stage artifacts
   must first put the staging root on its own filesystem**, because a hardlink to a file outside
   the root is otherwise readable. Decide before accepting that party's first artifact.
2. **The root's ancestors and mount topology are trusted.** `O_NOFOLLOW` protects the staging
   root's final component, not the directories above it. ⛔ A dedicated filesystem does **not**
   address this — an attacker who can substitute an ancestor redirects the whole staging root, and
   there is no mitigation in the import. Fix the path.

**Setting up a new deployment:** create the host directory, add the `:ro` bind to that
deployment's overlay, redeploy, and confirm the composed config shows the mount on
`prefect-worker` and on no other service.

### Upgrade procedure

For current SAPPHIRE application releases, use the single canonical receipt-consumption recipe in
[`docs/operations/mac-mini-deploy-runbook.md`](../operations/mac-mini-deploy-runbook.md#release-identity-receipt).
That recipe is the copy-pasteable procedure. This section records the generic gate and rollback
contract it must satisfy.

0. After incoming receipt identity has been verified, but before stopping workers or running `init`,
   preserve rollback anchors for the currently running default and Aquacast image IDs. Store rollback
   evidence outside the checkout so later clean release-receipt builds are not dirtied. Retain the
   prior release receipt when one exists; a first legacy cutover may only record that no prior receipt
   is available. Existing anchors/evidence must be no-overwrite: matching retry evidence is accepted,
   but mismatches fail closed before any mutating deploy command. Application images are local-only
   unless a future registry receipt explicitly says otherwise.
1. Consume a verified release receipt for both application image variants:
   `sapphire-flow:<version>` and `sapphire-flow-aquacast:<version>`. Set
   `SAPPHIRE_RELEASE_VERSION`, `SAPPHIRE_SOURCE_REVISION`, `VERSION`, and `RELEASE_RECEIPT` from
   the owner-approved receipt. Do not invent these values from local tags. The receipt-consumption
   recipe captures the previous public `.env` identity (including absent legacy keys) before it
   atomically persists the verified incoming identity triple; it never copies secret-bearing `.env`
   bytes into rollback evidence.
2. Run the release identity preflight before any mutating Compose command. It must verify the
   requested version/source, rendered services from both host overlays, both expected image tags,
   and immutable local image IDs from the receipt.
3. Do not rebuild or implicitly pull application images after the receipt passes. Use
   `--no-build --pull never` for receipt consumption. A rebuild creates new mutable-tag image IDs
   that the receipt did not prove.
4. Stop both v0 workers (`prefect-worker` and `prefect-worker-ingest`; v1 equivalent:
   `prefect-worker-ops` and `prefect-worker-training`) only after identity verification passes.
5. Run `init` from the verified default image with explicit no-build/no-pull options:
   `docker compose -f docker-compose.yml -f docker-compose.macmini.yml run --rm --build=false --pull never init`.
   `init`/migration success must happen before restarting services.
6. Restart the stack from the already-verified local images with both host overlays and no build or
   pull: `docker compose -f docker-compose.yml -f docker-compose.macmini.yml up -d --no-build --pull never`.

The private-clone tokens `RECAP_DG_CLIENT_TOKEN` and `AQUACAST_TOKEN` are build-time secrets for the
separate receipt build/proof command only. Compose passes them as BuildKit secrets when building;
never pass tokens as build arguments, commit their values, or require them for receipt consumption.
Only the Aquacast variant receives `aquacast_token` and `WITH_AQUACAST=1`; the default variant stays
torch-free.

> **Plan 098 note**: both v0 workers must be quiesced in step 2 before `init`/`alembic upgrade head` re-runs — leaving `prefect-worker-ingest` running during the upgrade breaks the sequence. Phase 1 (routing `ingest-observations` to the `ingest` pool) and Phase 2 (the `prefect-worker-ingest` container that serves it) ship together in a single image build + compose update; a partial deploy leaves the `ingest` pool workerless and the obs feed dead.

### Rollback

No schema downgrade path — rollback = restore from backup + redeploy previous image tag. Migrations must be backwards-compatible for one version (additive only: new columns nullable, no destructive changes in a single release). This means the previous image tag can run against the new schema during the migration window.

**Reviewer access tokens (Plan 401, migration `0061`)** — an image older than Plan 401
cannot parse the `reviewer` role (it reads roles fail-closed), so a single reviewer row —
revoked or not; `revoke` only sets `disabled_at` — crashes its token listing and turns a
reviewer request into a 500 instead of a 401. **After any backup restore, and immediately
before starting an image older than Plan 401, delete every reviewer token** as the
database owner (the API role has no DELETE on `access_tokens`; there is no cascade, so the
scope rows go first):

```bash
docker compose exec -T postgres psql -U ${DB_USER:-sapphire} -d sapphire
```

```sql
DELETE FROM access_token_stations
  WHERE token_id IN (SELECT id FROM access_tokens WHERE role = 'reviewer');
DELETE FROM access_tokens WHERE role = 'reviewer';
```

Not before the restore — the restore would bring them back. `0061`'s `downgrade()` refuses
while any reviewer row exists and prints these same statements; the migration never
deletes tokens itself.

**Two-release column tightening (Plan 115a/115c)** — `station_weather_sources.role`
illustrates the additive-then-tighten pattern for a column that must eventually be
`NOT NULL`: migration `0030` (115a) adds `role` **nullable**, backfills it, and applies
a NULL-tolerant `CheckConstraint("role IS NULL OR role IN ('forecast','reanalysis')")`
so the previous image tag can still write an unroled row during the rollback window. A
later migration (115c — revision number TBD at implementation time; `0032` was taken by
082's recap Gateway polygon-binding table, and `0033` was then taken by 115b5's Release B
camels-ch retire migration, see below — run `alembic heads` against `main` to pick the
next free slot) tightens the column to `NOT NULL` only once that rollback window has
closed. Do not collapse the two into one release — the nullable step exists specifically
so `0030` stays backwards-compatible with the pre-115a image per the rule above.

**Two-release reader flip + camels-ch retirement (Plan 115b4/115b5)** — the
reanalysis-reader default flip was deliberately isolated from the CAMELS-CH
weather-binding retirement as TWO SEQUENCED releases on this standard deploy path (no
bespoke alembic targets), because `init` runs `alembic upgrade head` **before** any
worker/API confirms the new reader is actually serving. Concretely, this meant the
Release B migration could not merely be *documented* as later — it had to be physically
**absent from `main`'s Alembic head** until Release A was confirmed serving: Release A's
code shipped with **no `0033` file in `alembic/versions/`**; the migration was authored
on a separate branch (`115b5`, see `docs/plans/archive/115b5-camels-ch-retire-migration.md`), to
be merged to `main` **only after** the Release-A staging deploy-gate below had passed —
that gate was met 2026-07-17. Once merged, `alembic heads` shows a single head, `0033`.

- **Before Release A** (§5C, distribution-shift gate): run
  `uv run python scripts/audit_distribution_shift.py` against the target deployment's
  `DATABASE_URL` — it enumerates every ACTIVE station/group model assignment and flags
  any whose declared `past_dynamic_features` overlap the parameters whose SOURCE changes
  under the flip (precipitation/temperature/temperature_min/temperature_max/
  relative_sunshine_duration). This is a LIVE-DB check, not a repo-review inference —
  disposition (retrain, or hold the flip for affected stations/groups) any flagged model
  BEFORE proceeding.
- **Release A** (§5A–5D + phase-6 loudness/guards): the hybrid parameter-drop fix, the
  MeteoSwiss-only priority chain (no CAMELS-CH tier), and flipping
  `DeploymentConfig.reanalysis_source` default to `"hybrid"`. **Ships with NO new
  migration** — it is a pure code/config deploy on the existing schema. The `camels-ch`
  weather binding, if present, no longer *selects* any rows post-flip (MeteoSwiss wins
  every parameter's priority chain — there is no CAMELS-CH tier to fall back to), but it
  still **supplies station membership** to the hybrid reader (`fetch_reanalysis_bindings`
  reduces to station_ids before fetching) until a replacement binding exists — which is
  exactly why Release B's retire is guarded rather than a bare `DELETE`.
  Follow the standard upgrade procedure above, then confirm on staging: `ingest-weather-history`
  reports a non-zero effect (§6B health-by-effect, not `rows_stored`), a station serves
  past-dynamic features via the MeteoSwiss chain, and a forecast cycle completes on the
  new series. **A green flow is not evidence** — check the `weather_history_ingest`
  `PipelineHealthRecord`s and a direct dashboard forcing-endpoint read.
- **Release B** (§5E, plan `115b5`, migration `0033`): retires the `camels-ch`
  `station_weather_sources` binding, guarded IN the migration (a SELECT + raise, atomic
  with the DELETE, using the reader's effective-membership predicate) so no station is
  left with zero reanalysis bindings. The `115b5` branch merges to `main` — and is only
  THEN deployed — **only after** Release A is confirmed serving on staging (the gate
  immediately above; met 2026-07-17). Deploy on the same standard upgrade procedure
  (`alembic upgrade head` now includes `0033`, because the merge added it to `main`). The
  `historical_forcing` rows tagged `camels-ch` are **not** touched by this migration — they
  remain the Plan 115b3 validation reference + audit trail, readable by a direct
  source-keyed fetch. Confirm after deploying: the `camels-ch` weather binding is gone, its
  forcing rows are still readable directly, and a forecast cycle still completes.

**Rollback for both releases is the standard path** (restore from backup + redeploy
previous image tag, per the rule above) — `0033`'s `downgrade()` is a deliberate NO-OP
(logs a warning, does not raise, keeps the migration chain mechanically traversable)
rather than claiming a schema-level reversal it cannot honestly provide (the deleted
binding rows' station set cannot be reconstructed from what remains in the database).

**Ingest-worker rollback (Plan 098, extended by Plan 176)** — if the combined deploy lands but `prefect-worker-ingest` then fails to start or crashes (e.g. missing `/data/artifacts` tmpfs, too-low `mem_limit`, missing `db_password`, or a wrong overlay path), `init` has already re-routed the ingest-pool deployments and the `default` worker no longer claims them, so those feeds are **dead** until recovery.

> ⚠️ **TWO deployments now live on the `ingest` pool, not one.** Plan 176 moved `collect-bafu-observations` there alongside `ingest-observations`. A rollback that reroutes only `ingest-observations` leaves the **BAFU observation collector stranded on a pool with no worker** — it will never run, and because the collector's own alerting is a *freshness heartbeat*, the symptom is a stale-heartbeat alert some time later rather than an obvious failure at rollback time. Reroute **both**, or keep `prefect-worker-ingest` running.

Restore the pre-098 state (LATE obs, not dead obs):

0. **Before opening the upgrade window**, tag the current image as a rollback anchor. The project ships no registry-publish workflow (see "No image publish / release workflow" below), so images are local-only — if the pre-upgrade image is pruned there is nothing to roll back to. Confirm the current tag with `docker images sapphire-flow --format "{{.Tag}}"`, then `docker tag sapphire-flow:${OLD_VERSION} sapphire-flow:rollback-backup`.
1. `docker compose stop prefect-worker prefect-worker-ingest` — quiesce both workers.
2. **Rebuild** with `register_deployments.py` reverted to all-`default` routing (no `INGEST_POOL`; **both** `ingest-observations` **and** `collect-bafu-observations` route to `WORK_POOL = "default"`), then `docker compose up -d --build`.

   > ⚠️ **Do NOT substitute "point `VERSION` back to the previous image" here.** These two are not equivalent, and the difference is what strands a feed. This emergency path exists to remove the `ingest` worker — but *every* released image from Plan 098 onward routes at least one deployment to `INGEST_POOL` (098: `ingest-observations`; 176: the collector too). Rolling back to an older image and then starting only `prefect-worker` re-creates the exact fault you are recovering from, just on a different deployment. **Image rollback is for a bad release; routing rollback is for a bad worker — they are separate procedures.** If you genuinely need both, do the image rollback first, then apply the routing patch on top and rebuild. If the revert also crosses a DB-migration boundary, follow the schema-rollback note above (restore from backup + redeploy). 098 itself ships no migration, so this applies only if 098 is bundled with a migration-carrying release.
3. `docker compose run --rm init` — re-registers **both** `ingest-observations` and `collect-bafu-observations` back onto the `default` pool (`init` is idempotent). **Verify BOTH before stopping the ingest worker**, because a deployment left on `ingest` is silently workerless and only surfaces later as a stale-heartbeat alert:

   ```
   for d in ingest-observations collect-bafu-observations; do
     docker compose exec -T prefect-worker prefect deployment inspect "$d/$d" | grep -i work_pool
   done
   ```
4. `docker compose up -d prefect-worker` **without** the `prefect-worker-ingest` service — the `default` worker serves both feeds again. Note the archive volume: `bafu_observation_archive` must be mounted on whichever worker runs the collector, or its writes fail *after* a successful fetch (which reads as a collector bug, not a deploy one).

The symmetric partial-deploy failures (Phase 1 without Phase 2 → workerless `ingest` pool; Phase 2 before the pool is created → ingest worker polls an empty pool) reduce to the same recovery: revert routing to `WORK_POOL`, re-run `init`, run only the `default` worker.

## Log management

### Container log driver

All containers: `json-file` with `max-size: 50m`, `max-file: 5`. Set in `docker-compose.yml` logging config. **→ DECISION (plan 013)**: At ~1000 stations, log volume scales ~20× (see line 145). For deployments exceeding ~300 stations, increase to `max-file: 10` for the worker container or route structured logs to a persistent sink to preserve diagnostic history during incidents.

### Application logging

See [`docs/standards/logging.md`](logging.md) for the full logging strategy: framework configuration, mandatory context fields (including `model_id` and `group_id` for Flow 13), event naming taxonomy, log levels, and security constraints. Summary:

- Framework: `structlog` (JSON in prod, console in dev)
- Logger per module: `structlog.get_logger(__name__)`
- No `print()` — enforced by ruff rule `T201`
- Prefect log level: `PREFECT_LOGGING_LEVEL=WARNING` in production (see `logging.md` § Prefect-specific settings for rationale)

### Caddy access logs

JSON format, auto-rotated by Caddy. Include: timestamp, client IP, method, path, status, latency.

### Prefect flow logs

Retained in Prefect database. Retention: 30 days (configured in Prefect server settings). Older logs pruned automatically. **Plan 013 note**: At ~1000 stations, Prefect DB log volume grows ~20× — monitor Prefect DB disk usage alongside application data growth.

### Disk impact

With 4 forecast cycles/day and 48 obs ingest runs/day, estimated log volume is ~100 MB/day at ~50 stations before rotation, scaling roughly linearly with station count (~340 MB/day at ~170 stations, ~2 GB/day at ~1000 stations). The `max-file: 5` x `max-size: 50m` = 250 MB cap per container. 8 containers x 250 MB = ~2 GB maximum disk usage for container logs. v0 has 7 containers (no PgBouncer, two workers instead of three). At ~1000 stations, the 250 MB cap causes logs to rotate within hours — see plan 013 DECISION on line 125.

## Systemd integration

For production VMs, Docker Compose is managed by systemd to survive reboots:

```ini
# /etc/systemd/system/sapphire-flow.service
[Unit]
Description=SAPPHIRE Flow
Requires=docker.service
After=docker.service

[Service]
Type=oneshot
RemainAfterExit=true
WorkingDirectory=/opt/sapphire
ExecStart=/usr/bin/docker compose up -d
ExecStop=/usr/bin/docker compose down
TimeoutStartSec=120

[Install]
WantedBy=multi-user.target
```

Enable: `systemctl enable sapphire-flow`. The stack starts automatically on VM boot.

## Container health checks

Specified in `docker-compose.yml` per service:

```yaml
postgres:
  healthcheck:
    test: ["CMD-SHELL", "pg_isready -U sapphire"]
    interval: 10s
    timeout: 5s
    retries: 5

pgbouncer:
  healthcheck:
    test: ["CMD-SHELL", "pg_isready -h localhost -p 6432"]
    interval: 10s
    timeout: 5s
    retries: 5

prefect-server:
  healthcheck:
    test: ["CMD-SHELL", "curl -f http://localhost:4200/api/health || exit 1"]
    interval: 15s
    timeout: 10s
    retries: 3

api:
  healthcheck:
    test: ["CMD-SHELL", "curl -f http://localhost:8000/api/v1/health || exit 1"]
    interval: 15s
    timeout: 10s
    retries: 3
```

Workers do not have Docker-level health checks — their liveness is monitored by Flow 4 (watchdog) via the `PipelineStatusSource` Protocol and by the host-level cron watchdog via the `/api/v1/health` endpoint.

## Image tagging and versioning

> Supply-chain policy — digest pinning, CI action SHA pins, CVE scanning, SBOM generation, and dependency-update automation — is defined in [`docs/standards/security.md`](security.md) § Supply chain. This subsection describes the **operational workflow** around those rules. It does not duplicate the normative policy; consult `security.md` for the authoritative controls.

Three distinct concepts live under "image tagging" in this repo. They are not interchangeable, and only the first is an operator-managed tag-bump workflow.

### Locally built `sapphire-flow` app image — version tags

- Tag format: `sapphire-flow:${VERSION}`. For owner-published canonical releases, `${VERSION}` must equal `SAPPHIRE_RELEASE_VERSION` and is checked by `uv run python tools/compose_release_identity.py` before compose builds. For developer builds, `${VERSION}` may be a Docker-safe tag while `SAPPHIRE_RELEASE_VERSION` keeps the PEP 440 runtime package identity.
- Operators persist the public identity triple in repo-root `.env`: `VERSION`, `SAPPHIRE_RELEASE_VERSION`, and `SAPPHIRE_SOURCE_REVISION`. Fresh shells, launchd startup, bootstrap, and automated Compose consumers must read that persistent identity, not rely on a prior deploy shell's exports.
- This is the only image reference in the stack that moves on a normal deploy cadence.

### Release identity tags and receipts

TEMPORARY development-phase rule (`DEV_PHASE_ALLOW_UNCHANGED_TARGET` in
`tools/release_target.py`, plan `docs/plans/2026-11-24-temporary-release-target-freeze.md`):
a PR may leave `RELEASE_TARGET` unchanged, or advance the sole `RELEASE_TARGET` patch
exactly once from its tested base. The owner reverts this rule when the rapid-development
phase ends; the strict rule is then back in force: each non-docs-only PR advances the
target patch once from its tested base, including tooling PRs.
This target is release intent, not package identity. Package versions
remain dynamic and come from Git release identity at build time. The old automatic
`tag-main.yml` publisher remains retired.

Further commits in the same PR do not bump again. Do not edit literal package
versions, `uv.lock` for version churn, or generated SCM version metadata.
Agents never create release tags, publish release state, or merge PRs.

Use an already installed project interpreter directly:
`.venv/bin/python -I tools/release_target.py bump --base-sha <full-base-sha>`.
There is no wrapper-triggered project sync/build. Strict raw target and exact single-file
bump config checks precede both no-op and tool execution. The isolated pinned tool
`bump-my-version==1.6.0` writes the patch; it never commits or tags. Already-next targets
are no-ops; divergent targets refuse. Initial bootstrap is limited to the exact historical
base/seed in Plan521. Recheck those facts before bootstrap publication/rebase.

The PR lint check uses existing full-history checkout and requires HEAD=`github.sha`
with a merge commit of exactly two parents: the second equals the event head, and the
first equals the event base or is a descendant of it (main may move before GitHub builds
the merge). That first parent is the tested base. The check then compares regular Git
target blobs. Under the development-phase rule, with A the target at the unique
merge-base, B at the tested base,
H at the PR head and M at the tested merge, a PR passes when H equals A and M equals B
(untouched), or H equals B+1 and M equals H (one patch over the tested base); major/minor
never change. A second PR that still carries a bump after another bump landed (H equals B,
not A) fails: drop its bump commit. A zero or multiple merge-base, or a missing or invalid
target at the merge-base, fails. The bootstrap base keeps the strict path. With the rule
off, head and merge targets must agree and equal base patch+1 with unchanged major/minor.

The only exemption is strictly docs-only changes. Allowed paths are root `README.md`
and `AGENTS.md`, plus direct (not nested) `.md`, `.rst`, or `.txt` prose files in
`docs/`, `docs/plans/`, `docs/standards/`, `docs/operations/`, `docs/runbooks/`,
`docs/deployment/`, `docs/decisions/`, and `planning/visions/`. Hidden files are not
allowed. In particular, API contracts (`docs/spec/`), requirements, examples, assets,
scripts, configuration and dependencies are not exempt. All changed entries must
be non-executable regular Git files (mode 100644) on each existing side. Additions,
deletions and prose-to-prose renames qualify; code-to-prose renames, mode/type changes,
symlinks and gitlinks do not. Rename detection is disabled and paths are NUL-delimited.

Both the unique merge-base→PR-head diff and tested-base→tested-merge diff must pass
this allowlist; `RELEASE_TARGET` must be unchanged in each diff. Thus a stale docs branch
may retain its old head target while the tested merge preserves the newer base target;
it cannot modify or revert that target. Ambiguous merge bases are not exempt. A docs
PR that changes the target instead follows normal bump arithmetic (in development-phase
mode the docs exemption is subsumed by the rule above). All commit identity,
checkout and ordered-parent checks still run. No workflow, job, required check name or
other validation is skipped for these prose-only PRs.

The one other reduced path is a PR whose every changed file is a regular, non-executable
file under `docs/site/` (the public documentation site). The `scope` job
(`tools/ci_scope.py`, plan `docs/plans/2026-12-16-docs-site-ci-lane.md`) checks both the
merge-base→head and the tested-base→merge diffs; anything else, any error and every push
to `main` takes the full path. For a qualifying PR the unit, coverage, wheel-only,
integration, image-build and AquaCast proof jobs are skipped; `lint` (including the
release-target rule and the Trivy filesystem scan), `dependency-safety` and the
Documentation Pages `prepare` check still run. Pushes to `main` run every job and
`ci-attest` unchanged. A PR can edit the workflow or the scope script itself, so review
of `.github/**` and `tools/**` changes is the guard for the lane. A matrix job skipped by
the gate reports as one skipped check named after the job (`unit`, `integration-shard`),
not as its legs, so branch protection must require only job-level contexts such as
`lint` and `integration`.

Before merging, the owner must verify current remote base/head and matching successful
CI. If the base moved, rerun CI against the new pair (and, with the rule off, update the
target). This required owner checklist is not a claim of enabled GitHub strict
protection. In development-phase mode same-target landings are allowed; the owner
instead checks before each release that the target is above the release state, and lands
a bump PR if not. With the rule off, the owner must
prevent parallel PRs from landing with the same unchanged target through stale-green
checks. Minor/major changes require an explicit checker policy change and owner review,
not merely a different bump command. The checker itself needs owner review; it is not
tamperproof against changes to workflow or checker code.

After a reviewed merge, the human owner publishes release identity from a clean
reviewed `main` checkout with `tools/release_identity.py publish`.
The helper verifies the canonical remote, fetched `main`, existing release tags,
old-publisher quiescence, and `refs/heads/release-state` before it attempts one
atomic tag/state push. For NEW publication, the requested version must equal the
raw target at the exact source commit before NEW token/tag construction. A validated
historical same-pair acknowledgment remains valid without a target, as do old receipts;
old token reconstruction during validation may write local deterministic Git objects.
It is not a deployment command, not a deployment receipt, not a branch-protection
replacement, and not a release ledger for external consumers. Bootstrap requires
explicit complete paginated evidence that the retired old tag workflow has no
nonterminal runs. Before the first owner bootstrap after retirement, verify the
read-only numeric workflow endpoint for the former `.github/workflows/tag-main.yml`
publisher and complete unfiltered run pagination; pre-retirement samples are not
quiescence evidence.

`tools/release_identity.py build-receipt --receipt PATH` writes a
credential-free JSON receipt atomically and refuses to overwrite an existing
path. The receipt records the version, source SHA, Git tree, remote tag object,
release-state, local image IDs, labels, and runtime import results. Local image
IDs are not registry digests.

#### Select a published release for installation

From a clone with the canonical `origin`, select the latest published release once
and save the result outside the checkout:

```bash
uv run --no-project python tools/release_identity.py resolve --output /private/deployment/release-selection.json
```

For reproduction, add `--version X.Y.Z` with an explicitly chosen published version.
Omitting it means the current validated `release-state`, not the target on main or
a Docker `latest` tag. Legacy tags from before the canonical publisher are not
accepted. Missing or inconsistent release state, an unpublished/noncanonical
version, or an occupied output path returns exit 2 without replacing a selection.
Success returns 0 and prints the saved JSON path.

The command fetches metadata into local private Git refs and may reconstruct local
validation objects. It never pushes, checks out a revision, builds/pulls images,
starts services or accesses secrets. Keep the saved selection for the entire
installation; later publication does not change it. A new output path deliberately
makes a new selection. Source-CI reuse and ordinary delivery checks still apply.

Use the fields directly with the existing installation and delivery interfaces:

| Selection field | Existing consumer |
| --- | --- |
| `package_version` | Installation TOML `[environment].VERSION` and `SAPPHIRE_RELEASE_VERSION`; delivery/build `version` |
| `source_revision` | Installation `[environment].SAPPHIRE_SOURCE_REVISION`; clean application checkout at this commit; delivery `source` |
| `remote_tag` | Published tag to select for the existing Actions delivery workflow |
| `remote_tag_object`, `git_tree` | Compare with the delivery record's `tag_object` and `tree` (artifact receipt: `remote_tag_object`, `git_tree`) |
| `observed_release_state` | Authority snapshot at selection time; a new delivery's admission must independently match its current release state |

This JSON has `kind: "release-selection"`; it is **not** an image or delivery
receipt. Obtain the matching image IDs/archive/checksums from the existing
[delivery procedure](../deployment/actions-staging-release.md). Check its
version/source/tag/tree binding against the selection and retain its own original
receipts. An older delivered release can have a different recorded release-state
from today's selection snapshot; do not rewrite that receipt or substitute this
snapshot for delivery evidence. Existing delivery race checks remain unchanged.
If images are unavailable, complete that delivery; do not silently switch versions.

Copy the selected version/source into the private installation file, use its clean
matching application checkout and already loaded images, then follow the
[installer's preview/install steps](../deployment/profile-installation.md). The
selector does not change an installation file or make an unsupported recipe valid.

Docker deployment image tags still use the operator-provided `${VERSION}` value.
Builds also require `SAPPHIRE_RELEASE_VERSION` and `SAPPHIRE_SOURCE_REVISION` so
the image labels and runtime import can be tied to the verified release tag.
The native `uv` project cache keys include `pyproject.toml`, Git commit/tag
state, and `SETUPTOOLS_SCM_PRETEND_VERSION_FOR_SAPPHIRE_FLOW`.
That invalidates editable-root metadata when the pretend version changes or is
cleared, without making dependency download caches miss on every commit.

CI image proof is feature-branch evidence, not official release evidence. The
existing default image job builds and scans the default image once, then checks
release labels, runtime package identity, packaged resources, and absence of
Aquacast/Torch against the captured immutable image ID after the scan/SBOM/smoke
gates. A separate Aquacast-only sibling job builds `WITH_AQUACAST=1` with the
existing BuildKit secrets, verifies Aquacast/Torch presence plus the SAP3
Aquacast shim registration boundary, and uses `load: true`, `push: false`, and
no build-record, image, or cache upload. It preserves the exact Dependabot
degraded-secret rule:
only a pull request triggered by `dependabot[bot]` with absent `AQUACAST_TOKEN`
and reliably unchanged `uv.lock` may skip Aquacast proof without claiming it.

## Gate lifecycle: developer edit → CI → merge

<!-- Added by Plan 070 §D-Final-Pass — consolidates A3 (AGENTS.md pre-commit section),
     B2 (uv run check subsection), and C1 (extended tiers table) into one narrative. -->

Two gates protect every change before it reaches `main`:

1. **Developer-tier gate (pre-commit + pre-push)** — local hooks catch lint, format, and secret-pattern issues before `git commit` completes. The slower pyright ratchet runs at `pre-push` so commits stay fast while type regressions are still blocked before they leave the machine.
2. **CI gate (GitHub Actions)** — thorough, remote, fires on push and PR. Catches what pre-commit misses: integration tests (require postgres + system deps), image builds, Trivy CVE scans, SBOM generation, and the wheel-only guard.

**The parity invariant**: a developer should never push a commit that CI will reject for a reason their local environment could not have surfaced first.

### Contributor setup and local checks

Use `uv` exclusively for Python dependencies and project commands:

```bash
uv sync
uv run pre-commit install --hook-type pre-commit --hook-type pre-push --hook-type post-commit
uv run ruff format
uv run ruff check --fix
uv run pre-commit run --all-files
```

Use `uv add` / `uv remove` for dependency changes and `uv run` for scripts and
checks. Run only reviewed hooks; inspect unfamiliar agent configurations first.
Reinstall all three hook types when upgrading a clone that lacks `post-commit`.
The post-commit main-branch reminder warns about unpushed work; it never blocks.

Ruff hooks are check-only: format and fix before staging. The whitespace and
end-of-file hygiene hooks can modify files and refuse the commit; inspect and
restage their fixes before retrying. Hook bypass is not a normal workflow, and
CI remains the backstop. Release-target and SCM identity rules are defined in
**Image tagging and versioning** above; do not use retired per-commit package bumps.

### Full lifecycle flow

```
developer edits file
        │
        ▼
[pre-commit hooks — on git commit]
  • trailing-whitespace / end-of-file-fixer (mutating hygiene)
  • ruff format --check  (check-only, no auto-fix)
  • ruff check           (check-only, no auto-fix)
  • gitleaks             (secret-pattern scan)
  • DHM delivery filename guard rejects restricted DFL_/RT_ text files
        │ blocks commit on failure
        ▼
developer runs uv run check  (optional, pre-push confidence)
  • no arguments: ruff format --check src/ tests/ + ruff check src/ tests/ (lint-only)
  • optional focused paths under tests/unit or tests/fakes: same ruff checks, then pytest on those explicit paths (focused-not-full)
        │ mirrors the CI lint job's ruff steps; focused pytest is useful feedback, not full validation
        ▼
[pre-push hook — on git push]
  • uv run pyright --outputjson src/
  • tools/pyright_ratchet.py compares live errors with tools/pyright_baseline.json
        │ blocks push if pyright errors exceed the ratchet baseline
        ▼
git push / open PR
        │
        ▼
[CI gate — GitHub Actions ci.yml]
  Tier 1 lint     → ruff format --check, ruff check, trivy fs
  Tier 2 unit     → pytest tests/unit/ across FOUR sharded jobs, `-n auto` in each (system deps)
  Tier 2 unit-coverage → coverage combine over the four shards → one whole-suite number
  Tier 2 wheel    → wheel-only-guard (no-build uv sync)
  Tier 3 integration → pytest tests/integration/ across THREE parallel shard jobs; pytest is serial inside each (postgres service)
  Tier 4 build    → docker buildx build, trivy image, syft SBOM
  (Tier 5 e2e)    → not yet implemented
        │ all tiers green → PR is mergeable
        ▼
merge to main
```

**Timing tests never block (owner decision 2026-12-11).** A test whose only failure mode is elapsed time (a scaling ratio, a latency limit) carries `@pytest.mark.timing`. The normal integration steps select `-m "not slow and not timing"`; the `Run timing tests (non-blocking)` step runs them per shard and cannot fail the job, so the `integration` aggregate stays green. A miss shows up as a yellow `CI speed needs attention` warning annotation on the run and a block in that job's step summary naming the failed tests and measured values. Treat it as a request to look at CI speed in the next round, not a test regression. Do not mark a test `timing` if it also asserts correctness: it would lose its blocking power. The step overrides the default marker filter, so a `timing` test must not also carry `deployment`, `live` or other excluded markers. A warning means the tests missed their limit or did not run (collection or database errors included); the summary lists the FAILED/ERROR lines. The Swiss overview performance gate still blocks because it also checks query count, payload size and results.

Scheduled workflows run outside this push/PR path: `integration-nightly.yml` (03:00 UTC daily) covers `@pytest.mark.slow` and live-API tests, and (Plan 201 T3 layer 3) a full SEQUENTIAL `tests/unit/` run that catches test-ordering / global-state leaks the push/PR path's sharded, `-n auto` unit jobs cannot see; `live-lindas-weekly.yml` (Mondays 06:00 UTC) runs the BAFU LINDAS schema check. Both accept `workflow_dispatch` for out-of-cycle runs. First-fire run IDs are recorded in workflow header comments; see `.github/workflows/integration-nightly.yml` and `live-lindas-weekly.yml` headers.

### Local validation recipe and prerequisites

Use `uv` for every project command. The short command set below is a **partial
normal-code confidence pass**. It is useful before pushing, but it is not the
complete CI/local parity inventory:

```bash
uv sync --frozen
uv run check
uv run check tests/unit/test_check.py              # optional focused example; not full validation
uv run pytest tests/unit/ -n auto --cov=src/sapphire_flow --cov-report=term-missing
set -euo pipefail
PYTEST_ARGS="$(uv run python tools/integration_shards.py --pytest-args heavy)"
uv run pytest ${PYTEST_ARGS} --ignore=tests/integration/live -v -m "not slow and not timing"
for shard in rest rest2 rest3 rest4; do  # the hashed legs; ids are CATCH_ALL_SHARD_IDS
  PYTEST_ARGS="$(uv run python tools/integration_shards.py --pytest-args "$shard")"
  uv run pytest ${PYTEST_ARGS} --ignore=tests/integration/live -v -m "not slow and not timing"
done
uv run ruff format --check src/ tests/
uv run ruff check src/ tests/
uv run pyright --outputjson src/ > /tmp/pyright.json || true
uv run python tools/pyright_ratchet.py /tmp/pyright.json tools/pyright_baseline.json
```

The complete local parity inventory is the table in § CI workflow tiers plus
the commands below. Run what the change touches, and record any missing
prerequisite as a non-success / not-run condition, never as a pass. Replace
`<BASE_SHA>` with the PR base commit. Configure private Git credentials without
printing tokens.

```bash
# Credential-protected optional model boundary.
uv sync --frozen --extra aquacast
uv run pytest 'tests/unit/models/test_aquacast_shim.py::TestRealDiscovery::test_discover_models_returns_the_aquacast_model' -q

# Developer hooks, type ratchet, shell lint and default tests.
uv run pre-commit run --all-files
uv run pytest
uv run ruff format --check src/ tests/
uv run ruff check src/ tests/
uv run pyright --outputjson src/ > /tmp/pyright.json || true
uv run python tools/pyright_ratchet.py /tmp/pyright.json tools/pyright_baseline.json
shellcheck -x scripts/launchd/start-sapphire.sh scripts/launchd/watchdog.sh scripts/launchd/install-launchd.sh scripts/launchd/run-recap-probe.sh scripts/launchd/prune-docker.sh scripts/launchd/ensure-docker-desktop.sh scripts/launchd/run-nepal-forcing.sh scripts/launchd/docker-endpoint.sh scripts/bootstrap-mac-mini.sh

# PR/base-sensitive classifiers.
uv run python tools/check_map_contract_version.py --base-ref <BASE_SHA>
uv run python tools/dependency_safety.py --base-ref <BASE_SHA>

# Wheel-only guard. Order matters: the exception reinstall follows the guard.
uv sync --frozen --no-build --no-cache --no-install-project --no-install-package forecastinterface --no-install-package recap-dg-client
uv sync --frozen --no-cache --no-install-project --reinstall-package forecastinterface --reinstall-package recap-dg-client

# Image validation. Requires Docker and RECAP_DG_CLIENT_TOKEN in the local env.
docker buildx build -f Dockerfile -t sapphire-flow:local --load --secret id=recap_dg_client_token,env=RECAP_DG_CLIENT_TOKEN .
shipped=$(docker run --rm --entrypoint sh sapphire-flow:local -c 'ls /app/scripts' | sort)
expected=$(printf '%s
'   backfill_era5_land_history.py   backfill_meteoswiss_history.py   create_station_group.py   import_caravan_attributes.py   onboard.py   validate_forcing_reference.py | sort)
test "$shipped" = "$expected"
for script in $expected; do
  docker run --rm --entrypoint sh sapphire-flow:local     -c "python /app/scripts/$script --help" >/dev/null
done

# Filesystem and image supply-chain checks. Same scanners/severity as CI.
trivy fs --exit-code 1 --severity HIGH,CRITICAL --ignore-unfixed --scanners vuln --skip-dirs .venv .
trivy image --format json --output trivy-image.json --exit-code 0 --ignore-unfixed sapphire-flow:local
trivy convert --format table --scanners vuln,secret --severity HIGH,CRITICAL --exit-code 1 trivy-image.json
trivy convert --format sarif --scanners vuln,secret --severity HIGH,CRITICAL --output trivy-image.sarif trivy-image.json
syft sapphire-flow:local -o cyclonedx-json=sbom.cdx.json
```

Prerequisites decide which commands can really run:

- Private dependency access: `uv sync --frozen` needs the normal local Git
  credentials for `recap-dg-client`; the `aquacast` extra additionally needs
  access to `aquacast`. Missing credentials are a real non-success for local
  parity, not a pass.
- System libraries: unit and integration tests that import cfgrib/rioxarray/
  exactextract need the same native libraries CI installs (`libeccodes0`,
  `libexpat1`, `libgeos-c1v5`, or platform equivalents).
- PostgreSQL/PostGIS: each integration shard command needs a reachable database
  matching `DATABASE_URL`. CI provides one `postgis/postgis:16-3.4` service per
  shard runner, while many tests also create isolated Testcontainers databases.
  Locally use Docker or another PostGIS 16 service. Do not use xdist for
  integration.
- Docker: image smoke/build validation needs a Docker daemon and a local
  `RECAP_DG_CLIENT_TOKEN` env var for the build secret.
- Trivy, Syft and ShellCheck must be installed locally for their commands.
- Base references: `tools/check_map_contract_version.py` and
  `tools/dependency_safety.py` need an explicit base SHA locally. CI supplies
  the pull-request base SHA.

CI-only differences remain CI-only: GitHub secret availability checks,
Dependabot degraded-secret classification, PR changed-file API checks, artifact
upload/download, SARIF upload to code scanning, queue/retry timing, and
GitHub-hosted runner environment variance. Unit shards in CI use
`COVERAGE_CORE=sysmon` on Python 3.12 for statement coverage only, assert the
active measurement core, and fail if branch coverage, dynamic contexts or
concurrency plugins are enabled. The unit and integration jobs upload small
JUnit XML duration artifacts for 14 days. These artifacts aid diagnosis and do
not replace the existing coverage data, coverage combine step, scan gates or
severity thresholds.

The original integration split used six curated `heavy` files and a computed
`rest` shard. Its historical JUnit summed testcase times were 278.162s and
309.646s respectively; these are not current wall-time estimates.

On 2026-10-31, PR #430 run `41198457664` reached the 25-minute limit in
`rest` at 97% of tests, while `heavy` passed in 6m33s. The curated `heavy`
set now also includes `test_skill_data_use_isolation.py` and
`test_observation_unit_readers.py` (the latter moved to `mid` on 2026-11-25). Log timestamp differences attribute about
199s and 145s to those files; these are approximate, not JUnit durations or
proof of the new balance. Fresh passing CI jobs remain the acceptance gate.

On 2026-11-27 `test_native_selected_weather.py` (about 98s of JUnit test time)
moved from `heavy` to `mid` to offset heavy's fixed proof and gate overhead;
run ids and numbers are in the dated comment in `tools/integration_shards.py`.

On 2026-12-18 the curated `mid` group was dissolved and the catch-all split
into hashed `rest*` legs by `crc32("<salt>:<path>") % K`. On 2026-12-19 a fourth
hashed leg (`rest4`) was added and the largest curated heavy file
(`test_daily_forecast_one_shot_runner.py`, about 136 s) moved into the hash pool.
The salt (`CATCH_ALL_HASH_SALT`) was searched on the median per-file JUnit
seconds of ten main runs so the four legs hold 545/546/554/550 s of test time
against heavy's 470 s; with the measured fixed overhead (heavy ~190 s, others
~95 s) the predicted legs are all about 11 minutes.

**Adding an integration leg** (for example `rest5`), three steps:

1. Append the id to `CATCH_ALL_SHARD_IDS` in `tools/integration_shards.py`. The
   private-verification gates, the staging-release gate names and the `ci_attest`
   job inventory read that tuple, and the shell case label matches `rest[0-9]*`.
2. Append the id to the `shard:` line of the `integration-shard` matrix in ci.yml.
3. Run `uv run python tools/refresh_workflow_hash.py`, which rewrites the pinned
   `WORKFLOW_SHA256` in `tools/ci_attest.py` (the pin stays; only the command
   refreshes it).

`tests/unit/tools` fails with a message naming the file to fix if the matrix or
the shell label disagrees. About a fifth of the files change leg when K grows, so
re-measure and optionally change `CATCH_ALL_HASH_SALT` (any value is correct;
pick the one that balances the measured per-file seconds).

All shards remain serial internally, with unchanged filters and timeouts.
The computed catch-all and native collection proof retain every selected test
exactly once. Moving fixtures can duplicate container setup across runners;
measure actual job wall times before claiming a speed improvement.

### Known external-dependency caveats

The `live-lindas-weekly.yml` Monday 06:00 UTC schedule has exhibited intermittent failures (2 of 3 observed Monday-schedule runs failed as of 2026-05-11). Root cause is an upstream BAFU LINDAS publishing-pipeline issue, not a workflow defect — BAFU republishes the dataset later in the day, after which the same test passes. See [`docs/decisions/bafu-lindas-monday-window.md`](../decisions/bafu-lindas-monday-window.md) for the per-run evidence record. BAFU support contact: `abfragezentrale@bafu.admin.ch`.

### Cross-references

- Contributor setup and local checks above — hook installation and check-only policy.
- [`docs/plans/archive/070-precommit-and-gate-parity.md`](../plans/archive/070-precommit-and-gate-parity.md) — the plan that introduced the developer-tier gate and `uv run check`. A4 wires the pyright ratchet at `pre-push`, with CI as the backstop.
- [`docs/plans/064-supply-chain-hardening.md`](../plans/064-supply-chain-hardening.md) — predecessor plan that surfaced the "wired but unrun" gate problem this plan fixes. Introduced Trivy image scan, SBOM generation, and CI action SHA pinning.
- [`docs/plans/069-pyright-backlog-cleanup.md`](../plans/069-pyright-backlog-cleanup.md) — follow-on that supplied the pyright ratchet baseline and CI backstop consumed by Plan 070 A4.

See the CI workflow tiers table below for the per-step breakdown of the five workflow files it covers — `ci.yml`, `dependency-safety.yml`, `integration-nightly.yml`, `live-lindas-weekly.yml` and `live-lindas-weekly-autoretry.yml` — with local equivalents and CI-only reasons. The retired `tag-main.yml` workflow is deliberately absent from that table; release identity is documented in § Release identity tags and receipts.

## Private build-report receipt (local helper only)

`tools/receive_build_report.py` is a proposed SSH fixed-command capability, not a
workflow, installed channel or full private-CI acceptance gate. Its installation
and ownership prerequisites are in [security.md](security.md#bounded-build-report-upload-not-installed).
Do not give CI an existing deployment key or restore broad private-source secrets.

The operator's fixed JSON config has exactly `inbox` (canonical absolute path),
`upload_uid` (non-root integer), `max_bytes` (1..67108864) and `timeout_seconds`
(1..120). Unknown/duplicate keys and booleans-as-integers fail. No config is loaded
from client arguments or environment. The root-owned config must be readable by
the report principal without granting write access. A later SSH setup must bind
its one inbox to the approved candidate/run/attempt independently of report bytes.

Protocol: eight-byte unsigned big-endian payload length, exactly that many opaque
bytes, then EOF. Empty, oversized, truncated, trailing or stalled input fails.
Header validation happens before partial-file creation. The absolute input deadline
is not extended by incremental progress. Publication retains its pre-link deadline
check; a completed directory fsync is not retroactively rejected just because time
then advanced. The receiver-only addition supplied no sender; the A1 implementation below adds
a separate sender without changing this receiver contract.

| Best-effort fixed status | Exit | Meaning |
|---|---:|---|
| `REPORT_RECEIVED` | 0 | Local file closed, no-clobber published and fsynced. Not independently accepted custody. |
| `REPORT_REJECTED` | 1 | Invalid input/config, deadline, I/O failure, interruption or existing/stale state. |
| `REPORT_BUSY` | 2 | Another receiver holds the private inbox directory lock. |

Status uses bounded direct descriptor writes, not buffered stdout; SSH stdin and
stdout can share nonblocking state. Original descriptor blocking modes are
restored best-effort after use, without a blocking status write. A disconnected/
blocked client may receive no complete line. No raw exception, path, report byte, hash or dynamic log is exposed.
File state is authoritative after lost acknowledgement. Existing/uncertain final
files are never automatically replaced; failed cleanup may leave a stale partial.
The operator must inspect and reconcile without treating a retry as accepted proof.

Before use as build evidence, an administrator separately revokes/quiesces the
upload principal, copies regular completed bytes into administrator-owned new
inodes, verifies size/hash and attaches independent approved run metadata. The
uploader gets no access to that accepted storage. Retention and bounded cleanup
need an explicit operational policy; this helper never deletes accepted reports.
No public artifact fallback or alternate release authority is introduced.

Focused offline tests use real private temporary files/pipes/socketpairs and
injected clocks, with global conftest excluded. Run them as a non-root account in a
checkout whose ancestors are root/test-user-owned and not group/world-writable;
fixtures set private modes explicitly and fail rather than skip if these prerequisites
are absent. Hard-killed test processes may leave `.report-tests-*` synthetic scratch
directories in the checkout, requiring explicit local cleanup. The isolated results
are not a normal-conftest/full-suite pass, native Linux/SSH confinement proof,
private-output qualification, or permission to
trigger CI. Later host setup and a synthetic rehearsal still require the scoped
credential/admission controls, independent recommendation and actual orchestrator
provider approval. Owner merge, release publication and application activation
remain separate. Backup/recovery stays deferred and originals remain untouched.

## CI workflow tiers

This subsection describes the operational topology of `.github/workflows/ci.yml`. Policy rationale (why each scan exists, what severity thresholds apply, what the `.trivyignore` discipline is) lives in [`security.md`](security.md) § Supply chain.

Two workflow-level properties of `ci.yml` that the table below does not carry, because they are not `run:` steps:

- **Every job sets `timeout-minutes`** — `scope` 5, `lint` 20, `unit` 40 (per shard), `unit-coverage` 15, `wheel-only-guard` 15, `integration-shard` 30 (per shard), aggregate `integration` 2, `build-image-and-scan` 80, and `aquacast-release-image-proof` 35. A hung job therefore fails on its own rather than occupying a runner until GitHub's six-hour default expires.
- **The `unit` job is a four-leg SHARD MATRIX** with `fail-fast: false` — see § The unit-suite shard matrix below.
- **The `integration-shard` job is a five-leg SHARD MATRIX** (`heavy`, `rest`, `rest2`, `rest3`, `rest4`) with `fail-fast: false`. `heavy` first runs the selectable `performance` group in a fresh pytest process, then its sustained main group; it is the only curated group. Every other non-live test file is assigned to one of the hashed `rest*` legs by a stable hash of its path (`CATCH_ALL_SHARD_IDS` in `tools/integration_shards.py`), so a newly added integration file spreads over the legs with no curation. The `integration` job is a tiny aggregate that preserves the required check context and fails unless all integration shards succeed.
- **A workflow-level `concurrency` group** (`${{ github.workflow }}-${{ github.ref }}`) with `cancel-in-progress` enabled **on pull requests only**. Pushing again to a PR branch cancels the superseded run; pushes to `main` are never cancelled, because every commit landing there is a distinct state someone may need a verdict on.

<!-- Extended by Plan 070 §C1 — two new columns + per-run-step rows. -->
<!-- "Local equivalent" = command a developer types locally to reproduce. -->
<!-- "CI only? Reason" = "No" when there is a real local equivalent; "Yes — <reason>" when not. -->

| Tier | Job | `run:` step | Depends on | Local equivalent | CI only? Reason |
|------|-----|-------------|------------|-----------------|-----------------|
| **ci.yml** | | | | | |
| 0 | `scope` | `python3 -I tools/ci_scope.py --event "$EVENT_NAME" --base-sha … --head-sha … --merge-sha … --output "$GITHUB_OUTPUT"` — runs on every event, never skipped; `true` only for a `docs/site/`-only PR | — | Same command with the PR's base, head and merge SHAs | Yes — needs the PR event SHAs and a full-history checkout |
| 1 | `lint` | `Configure git auth for the private clones` (Plan 082 Task 2H; extended by Plan 159 for `aquacast`) | — | Two `git config --global url.<...>.insteadOf` rewrites: `recap-dg-client` unconditionally, and `aquacast` only when `AQUACAST_TOKEN` is non-empty (`ci.yml:47` — the guard exists so an EMPTY credential is never written, which would turn a would-be 404 into a confusing auth failure). A developer needs tokens with read access to reproduce either. | No — requires the `RECAP_DG_CLIENT_TOKEN` repo secret in CI |
| 1 | `lint` | `uv sync --frozen` | — | `uv sync` (developers typically have a synced venv already) | No |
| 1 | `lint` | `uv run ruff check src/ tests/` | — | `uv run ruff check src/ tests/` (also via `uv run check` and pre-commit) | No |
| 1 | `lint` | `uv run ruff format --check src/ tests/` | — | `uv run ruff format --check src/ tests/` (also via `uv run check` and pre-commit) | No |
| 1 | `lint` | `shellcheck -x scripts/launchd/start-sapphire.sh scripts/launchd/watchdog.sh scripts/launchd/install-launchd.sh scripts/launchd/run-recap-probe.sh scripts/launchd/prune-docker.sh scripts/launchd/ensure-docker-desktop.sh scripts/launchd/run-nepal-forcing.sh scripts/launchd/docker-endpoint.sh scripts/bootstrap-mac-mini.sh` (Plan 199 T2: `-x` follows the `source docker-endpoint.sh` line in four wrappers — plain shellcheck flags it SC1091; `prune-docker.sh`/`run-nepal-forcing.sh`/`docker-endpoint.sh` were previously omitted from this list) | — | Same command (also via pre-commit `shellcheck`, which also passes `-x`) | No |
| 1 | `lint` | `uv run pyright --outputjson src/ > /tmp/pyright.json \|\| true` | — | `uv run pyright src/` | No |
| 1 | `lint` | `uv run python tools/pyright_ratchet.py /tmp/pyright.json tools/pyright_baseline.json` | — | `uv run pyright src/` (then compare against `tools/pyright_baseline.json`) | No |
| 1 | `lint` | `Check map contract version` (Plan 402 T4/D14; `pull_request` only) — `uv run python tools/check_map_contract_version.py --base-ref "${{ github.event.pull_request.base.sha }}"`, fails a PR that changes `docs/spec/api-v1-map.openapi.json` without a greater `info.version` | — | `uv run python tools/check_map_contract_version.py --base-ref <base-sha>` against any base commit | Yes — needs the PR base SHA (`github.event.pull_request.base.sha`) and the checkout's `fetch-depth: 0` |
| 1 | `lint` | `aquasecurity/trivy-action` (fs scan, `uses:`) | — | `trivy fs --exit-code 1 --severity HIGH,CRITICAL --ignore-unfixed --scanners vuln --skip-dirs .venv .` | No (but requires trivy installed) |
| 2 | `unit` | Install system deps for cfgrib / rioxarray / exactextract | — | Brew/apt on the dev host (developer responsibility) | Yes — system-package install, not project-managed |
| 2 | `unit` | `Configure git auth for the private clones` (Plan 082 Task 2H; extended by Plan 159 for `aquacast`) | — | Same as `lint` row above | No — requires `RECAP_DG_CLIENT_TOKEN` |
| 2 | `unit` | `Detect uv.lock change (Dependabot degraded-coverage guard)` — checks the PR's `changed_files` count against the pull-request-files endpoint's 3000-file cap first, then `gh api --paginate .../pulls/.../files` matched on `filename` and `previous_filename` (Plan 185 D6) | — | n/a — only runs when `AQUACAST_TOKEN` is absent on a run `github.actor` attributes to Dependabot | Yes — reads the PR's changed-files count and list via `gh`, needs `pull-requests: read` |
| 2 | `unit` | `AQUACAST_TOKEN absent — fail` (Plan 185 D1 case 3) | — | n/a — fails only when the token is absent outside the one degrade-eligible case | Yes — reachability of `secrets.AQUACAST_TOKEN` is a CI-only condition |
| 2 | `unit` | `Install (aquacast extra)` — `uv sync --frozen --extra aquacast` (Plan 185 D1 case 1) | — | `uv sync --extra aquacast` (needs a local `aquacast` credential) | No — requires `AQUACAST_TOKEN` |
| 2 | `unit` | `Install (no aquacast extra — degraded)` — `uv sync --frozen` + `::warning::` (Plan 185 D1 case 2 / D3) | — | `uv sync` | Yes — only runs when `AQUACAST_TOKEN` is absent on a run `github.actor` attributes to Dependabot |
| 2 | `unit` | `Prove the aquacast shim test ran` — asserts `1 passed` on the shim's discovery test (Plan 185 D4) | — | `uv run pytest 'tests/unit/models/test_aquacast_shim.py::TestRealDiscovery::test_discover_models_returns_the_aquacast_model' -q` (requires the `aquacast` extra) | No (but requires `AQUACAST_TOKEN`) |
| 2 | `unit` | `Plan 201 regression — known ordering leak stays fixed (sequential)` — runs the 4-file Plan 201 reproducer sequentially and asserts it passes (Plan 201 T3 layer 2) | — | `uv run pytest -q tests/unit/cli/test_export_forecast_lab.py tests/unit/flows/test_compute_skills.py tests/unit/scripts/test_backfill_meteoswiss_history_script.py tests/unit/services/skill/test_combined_skill.py` | No |
| 2 | `unit` | `Run unit shard` — `COVERAGE_CORE=sysmon uv run pytest $(uv run python tools/unit_shards.py --pytest-args <shard>) -n auto --cov=src/sapphire_flow --cov-report= --junitxml ...` (Plan 319 + faster-feedback slice; runs once per matrix leg, asserts sysmon is the active statement-coverage core, and echoes that leg's wall-clock as a `::notice::`). Was a single unsharded `uv run pytest tests/unit/ … --cov-report=term-missing` step until 2026-09-24 | — | `uv run pytest tests/unit/ -n auto --cov=src/sapphire_flow --cov-report=term-missing` (requires system deps above; `-n auto` hides test-ordering/global-state leaks — see the `integration-nightly.yml` row below for the sequential check) | No (but requires system deps) |
| 2 | `unit` | `Upload this shard's JUnit durations` (`uses: actions/upload-artifact`, `retention-days: 14`, `if: ${{ !cancelled() }}`) | `Run unit shard` | n/a — local pytest prints durations when requested | Yes — writes a bounded diagnostic artifact and does not change failure handling |
| 2 | `unit` | `Upload this shard's coverage data` (`uses: actions/upload-artifact`, `if-no-files-found: error`) | `Run unit shard` | n/a — a local run needs no stitching | Yes — feeds the `unit-coverage` job |
| 2 | `unit-coverage` | `Configure git auth for the private clones` | — | Same as `lint` row above | No — requires `RECAP_DG_CLIENT_TOKEN` |
| 2 | `unit-coverage` | `uv sync --frozen` | — | `uv sync` | No |
| 2 | `unit-coverage` | `Download every shard's coverage data` (`uses: actions/download-artifact`, `pattern: unit-coverage-*`, `merge-multiple: true`) | `unit` (all legs) | n/a | Yes — reads the Actions artifact store |
| 2 | `unit-coverage` | `Combine the shards into one whole-suite number` — `uv run coverage combine coverage-data/shard.*.coverage` then `uv run coverage report --show-missing` (Plan 319 D2a) | the download step | `uv run pytest tests/unit --cov=src/sapphire_flow --cov-report=term-missing` (one unsharded local run already prints the whole-suite number) | Yes — only a sharded run needs combining |
| 2 | `wheel-only-guard` | `Configure git auth for the private clones` (Plan 082 Task 2H; extended by Plan 159 for `aquacast`) | — | Same as `lint` row above | No — requires `RECAP_DG_CLIENT_TOKEN` |
| 2 | `wheel-only-guard` | Step 1 = "the wheel-only guard": `uv sync --frozen --no-build --no-cache --no-install-project --no-install-package forecastinterface --no-install-package recap-dg-client` | — | Same command | No |
| 2 | `wheel-only-guard` | Step 2 = "post-guard temporary exception install": `uv sync --frozen --no-cache --no-install-project --reinstall-package forecastinterface --reinstall-package recap-dg-client` | Step 1 guard | Same command | No |
| 3 | `integration-shard` | Install system deps for cfgrib / rioxarray / exactextract | — | Brew/apt on the dev host (developer responsibility) | Yes — system-package install, not project-managed |
| 3 | `integration-shard` | `Configure git auth for the private clones` (Plan 082 Task 2H; extended by Plan 159 for `aquacast`) | — | Same as `lint` row above | No — requires `RECAP_DG_CLIENT_TOKEN` |
| 3 | `integration-shard` | `uv sync --frozen` | — | `uv sync` | No |
| 3 | `integration-shard` | `uv run python tools/integration_shards.py --check-partition` in the `heavy` matrix leg | current checkout and native pytest collection | Same command after `uv sync --frozen` | No |
| 3 | `integration-shard` | `Run Swiss overview performance gate` — the `heavy` leg runs the selectable `performance` group alone with the standard non-live/non-slow filters and a distinct JUnit file; `timeout-minutes: 3` | native partition proof and integration setup | Run the exact production benchmark node with postgres | No (but requires postgres) |
| 3 | `integration-shard` | `Upload failed Swiss overview performance evidence` (`uses: actions/upload-artifact`, one literal runner-temp JSON, `retention-days: 7`, `if-no-files-found: error`, `continue-on-error: true`, `timeout-minutes: 1`) | failed, non-cancelled `overview_performance` step in `heavy` | n/a — the local JSON remains at the configured output path | Yes — bounded failure diagnostic; upload failure cannot replace or hide the pytest failure |
| 3 | `integration-shard` | `PYTEST_ARGS="$(uv run python tools/integration_shards.py --pytest-args <shard>)"` followed by `uv run pytest ${PYTEST_ARGS} --ignore=tests/integration/live -v -m "not slow and not timing" --junitxml ...` (five parallel CI jobs, one each for `heavy` and the hashed `rest*` legs; pytest remains serial inside each job; live-API tests belong to the nightly, not the PR path) | performance gate first in `heavy`; no extra process in the `rest*` legs | Run each shard command separately; each needs postgres service + system deps | No (but requires postgres) |
| 3 | `integration-shard` | `Run timing tests (non-blocking)` — runs the shard's own `@pytest.mark.timing` tests (`-m "timing and not slow"`); any failure becomes a `::warning::` annotation plus a step-summary block listing the failed tests, and the step always exits 0 (`timeout-minutes: 3`, pytest wrapped in `timeout --kill-after=5 120`; a timeout or any non-zero exit except 5 is also only a warning) | `Run integration tests` | `uv run pytest <shard args> -m "timing and not slow"` | No (but requires postgres) |
| 3 | `integration-shard` | `Upload integration JUnit durations` (`uses: actions/upload-artifact`, unique `integration-junit-<shard>` names, `retention-days: 14`, `if: ${{ !cancelled() }}`) | integration pytest | n/a — bounded diagnostic artifact upload only | Yes — Actions artifact service |
| 3 | `integration` | Aggregate verdict: fail unless `needs.integration-shard.result == 'success'` | `integration-shard` | n/a — local equivalent is all three shard commands passing | Yes — preserves the existing required check context |
| 4 | `aquacast-release-image-proof` | `Prepare hosted runner capacity` — token-present only, `timeout-minutes: 2`, after checkout identity and before buildx; requires 20 GB free and conditionally validates/removes only the two stock SDK roots | exact GitHub-hosted job context | No destructive local equivalent. Contract tests execute only a temporary-root copy with fake commands. | Yes — exclusive to the disposable `ubuntu-latest` runner; never run the production script locally |
| 4 | `build-image-and-scan` | `docker/build-push-action` (`uses:`) — build app image, passing `secrets: recap_dg_client_token=<RECAP_DG_CLIENT_TOKEN>` (Plan 082 Task 2H) | — | `docker buildx build -f Dockerfile -t sapphire-flow:local --secret id=recap_dg_client_token,env=RECAP_DG_CLIENT_TOKEN .` | No (but requires Docker daemon + a local `RECAP_DG_CLIENT_TOKEN` env var) |
| 4 | `build-image-and-scan` | `aquasecurity/trivy-action` (image scan → JSON report, non-gating, `uses:`; Plan 180) | — | `trivy image --format json --output trivy-image.json --exit-code 0 --ignore-unfixed sapphire-flow:local` | No (but requires the image to be built + trivy installed) |
| 4 | `build-image-and-scan` | `trivy convert --format table ... --exit-code 1` (the gate; `run:`; Plan 180) | Trivy image scan (report) | `trivy convert --format table --scanners vuln,secret --severity HIGH,CRITICAL --exit-code 1 trivy-image.json` | No (but requires trivy installed) |
| 4 | `build-image-and-scan` | `trivy convert --format sarif` (`run:`; Plan 180) | Trivy image scan (report) | `trivy convert --format sarif --scanners vuln,secret --severity HIGH,CRITICAL --output trivy-image.sarif trivy-image.json` | No (but requires trivy installed) |
| 4 | `build-image-and-scan` | `github/codeql-action/upload-sarif` (`uses:`; Plan 180 T2) | Convert report to SARIF | n/a | Yes — writes to the GitHub code-scanning API, needs `security-events: write` on the job token |
| 4 | `build-image-and-scan` | `anchore/sbom-action/download-syft` (`uses:`, ×3 with retries) then `syft scan` (`run:`), then a mandatory SBOM-validity gate (Plan 309) | — | `syft sapphire-flow:local -o cyclonedx-json=sbom.cdx.json` | No (but requires syft installed) |
| 5 | `e2e` | _(no such job exists — never built. The only surviving trace is a comment at `ci.yml:475`. Full-pipeline coverage today is the `@pytest.mark.slow` `test_full_pipeline` (`tests/integration/test_e2e_pipeline.py`), run nightly.)_ | _(n/a — if built, Plan 064 gates it on `build-image-and-scan` only)_ | n/a | n/a |
| **dependency-safety.yml** (Plan 119) | | | | | |
| Unconditional (`pull_request`, every PR) | `dependency-safety` | `uv sync --frozen` | — | `uv sync` | No |
| Unconditional (`pull_request`, every PR) | `dependency-safety` | `uv run python tools/dependency_safety.py --base-ref "${{ github.event.pull_request.base.sha }}"` (Classify dependency-bump risk) | — | `uv run python tools/dependency_safety.py --base-ref <base-sha>` (any base commit) | Yes — requires the PR base SHA from the `pull_request` event context |
| **integration-nightly.yml** | | | | | |
| N | `integration-nightly` | Install system deps for cfgrib / rioxarray / exactextract | — | Brew/apt on the dev host (developer responsibility) | Yes — system-package install, not project-managed |
| N | `integration-nightly` | `uv sync --frozen` | — | `uv sync` | No |
| N | `integration-nightly` | `uv run pytest tests/integration/ -v -m "slow" --timeout=3600` | — | `uv run pytest tests/integration/ -v -m "slow"` (requires postgres + system deps) | No (but requires postgres + system deps) |
| N | `integration-nightly` | `uv run pytest tests/integration/live -v --timeout=3600 --override-ini "addopts="` | — | `uv run pytest tests/integration/live -v --override-ini "addopts="` (live external APIs) | No (but requires network + live external APIs) |
| N | `integration-nightly` | `uv run pytest tests/unit/ -q` (Plan 201 T3 layer 3 — the full unit suite in COLLECTION order, SEQUENTIAL, no `-n auto`; ratified scope note, fixer round 2026-08-28 — this job never installs the `aquacast` extra, so `test_aquacast_shim.py` skips via importorskip here, unlike `ci.yml`'s `unit` job; layer 3's job is ordering, not `aquacast` coverage) | — | `uv run pytest tests/unit/ -q` | No (but requires system deps) |
| **live-lindas-weekly.yml** | | | | | |
| W | `live-lindas-schema` | `uv sync --frozen` (Install dependencies) | — | `uv sync` | No |
| W | `live-lindas-schema` | `uv run pytest -m live_lindas -v` (Run live LINDAS schema check) | — | `uv run pytest -m live_lindas -v` (live external API) | No (but requires network + BAFU LINDAS up) |
| **live-lindas-weekly-autoretry.yml** | | | | | |
| Scheduled (event-driven) | `retry` | `gh run list ...` (Cap retries at 12 per day) | live-lindas-weekly.yml failure | n/a (event-triggered automation) | Yes — automation responding to a workflow event |
| Scheduled (event-driven) | `retry` | `sleep 300` (Wait 5 minutes for BAFU LINDAS to recover) | n/a | n/a (event-triggered automation) | Yes — bounded wait for upstream recovery |
| Scheduled (event-driven) | `retry` | `gh workflow run live-lindas-weekly.yml` (Re-dispatch live-lindas-weekly.yml) | sleep | n/a (event-triggered automation) | Yes — automation responding to a workflow event |

### Integration shard balance

`tools/integration_shards.py::NAMED_GROUPS` is the source of truth for `heavy`
and `mid` file membership; `rest` is its computed complement. New assignments should follow
JUnit durations, not test counts. Keep every test and parameter case in the moved
files; rebalancing changes placement, not coverage or the existing live/slow
exclusions.

Each leg has its own runner and PostGIS service. Pytest remains serial inside
each leg; fixtures also create their own Testcontainers databases. The native
partition proof and aggregate integration gate remain mandatory. Judge rebalances
by the slower leg's duration, including duplicated fixture setup, not summed file
durations. Do not add shared-database xdist to rebalance this suite.

On 2026-11-25 a third curated leg, `mid`, was added (plan
`docs/plans/2026-11-25-integration-shard-rebalance.md`). Basis: JUnit artifacts of
main CI runs `45607849353`, `45613021117`, `45640371082` and `45663947921`.
Before the change `rest` ran 20.6 min of pytest (JUnit 1209 s) against 11.9 min
for `heavy` (709 s). `mid` holds the 16 largest former-`rest` files by mean JUnit
time plus `test_observation_unit_readers.py` and `test_operator_role.py`, moved
out of `heavy`. The modelled legs are about 612 s (heavy), 653 s (mid) and 652 s
(rest) of test time from the four-run means; these supersede the plan's rev-2
provisional figures (586.8/664.2/667.1 s, from two runs). This is an estimate, not a measurement, and ignores the extra
proof collections and per-leg fixture setup. Re-balance from fresh JUnit, never per
PR. The partition proof still runs only in the `heavy` leg, so a stale or renamed
curated `mid` path surfaces as a `heavy`-leg failure. The staging-release gate
inventory (`GATE_NAMES`) and the private gate set gained `integration-mid`; the
receiver does not check gate names.

### The unit-suite shard matrix (Plan 319)

The `unit` job runs as a **four-leg matrix**, one leg per shard, each on its own
runner: `scripts`, `services`, `adapters-flows`, `rest`. `-n auto` (Plan 300)
stays **inside** each leg — the shards add runners, they do not replace
in-runner parallelism. `fail-fast: false`, so one red leg does not cancel the
other three's verdicts.

Why: `-n auto` already used every core of one runner, and `ubuntu-latest` gives
2-4 cores against 12 on a developer machine. The same suite took 12-13 minutes
in CI and under 3 minutes locally; more parallelism inside one runner could not
close that, more runners can. The trade is that **each leg pays the setup cost
in full** — checkout, `setup-uv`, and the `apt-get` step for cfgrib / rioxarray
/ exactextract — so four legs take four times the exposure to that step's known
stalls. That is the reason the shard count is four and not eight.

**The shard definitions live in `tools/unit_shards.py`, not in `ci.yml`.** The
workflow asks that module for each leg's pytest arguments
(`--pytest-args <shard>`), so no test path is written twice.

🔴 **The last shard is COMPUTED, never listed.** It is `tests/unit` with one
`--ignore` per path the named groups claim — "whatever the first three are not".
This is not a stylistic preference. A split that enumerates subdirectories
silently stops covering whatever it forgets, and **a test in no shard runs
nowhere and fails nothing**: the suite goes green having run less. An earlier
draft of Plan 319 enumerated the subdirectories and thereby dropped the 44 tests
that live in files directly under `tests/unit/` (`test_config.py`,
`test_check.py`, `test_structlog_cache_isolation.py` and others). Adding a named
group is safe; replacing the computed catch-all with a list is not.

`tests/unit/tools/test_unit_shards.py` proves the split **by collected node
id** — the union of the four legs' `--collect-only` ids equals the unsharded
collection as sets, with no id in two legs. A directory-level check would not
do: it cannot see the root-level files, and directory coverage plus a total
count cannot tell "each node ran once" from "one ran twice and another never".

Two things deliberately stay **unsharded**:

- **The Plan 201 sequential ordering-leak canary** runs its four named files in
  a fixed order and asserts an exact node id reports PASSED. It is pinned to the
  `scripts` leg (`if: matrix.shard == 'scripts'`) so the matrix cannot multiply
  it: one place, one run, unchanged.
- **Coverage** (Plan 319 D2a). Each leg writes a data file
  (`COVERAGE_FILE=coverage-data/shard.<shard>.coverage`, `--cov-report=` so no
  per-shard percentage is printed) and uploads it; the `unit-coverage` job then
  runs `coverage combine` + `coverage report --show-missing` for the single
  whole-suite number a PR reader has always seen. Four partial percentages, each
  looking like a regression against the old number, is what D2 rejected. The
  number remains **informational**: there is no `--cov-fail-under` in `ci.yml`
  or `pyproject.toml`, and adding one is a separate decision.

Each leg echoes its own wall-clock as a `::notice::`. Plan 319 D1 balanced the
shards on **collected counts**, which are a proxy for duration and not a good
one; that annotation is how the proxy gets checked against reality. If the legs
come out lopsided, the answer is a duration-based split (`pytest-split`), not a
hand-tuned group list.

### Private dependency credentials — both secret stores (Plan 185)

A private git dependency's token (`RECAP_DG_CLIENT_TOKEN`, `AQUACAST_TOKEN`) must be
mirrored into **both** the repo's Actions secret store and its **Dependabot** secret
store (Settings > Secrets and variables > Actions / Dependabot). GitHub structurally
withholds Actions secrets from Dependabot-triggered runs — they see only the Dependabot
store — so a token present in one and not the other is invisible to exactly the PRs
that need it, and the failure reads as a broken dependency install, not a missing
credential (`fatal: could not read Username for 'https://github.com'`).

The `unit` job's `--extra aquacast` install (`ci.yml:103` at introduction, Plan 159)
guards against this: when `AQUACAST_TOKEN` is unreachable on a run `github.actor`
attributes to Dependabot, and that run's PR does not touch `uv.lock`, it degrades to a
plain `uv sync --frozen` with a visible `::warning::` naming the lost
`tests/unit/models/test_aquacast_shim.py` coverage. An absent token on a
non-Dependabot-triggered run, or any no-token PR that changes `uv.lock`, still fails.
**A missing Dependabot-store copy is indistinguishable from structural withholding**, so
it takes the degraded path when `uv.lock` is unchanged — the guard cannot tell them
apart, and this is the accepted limit of the mechanism. Every failing case — a PR
(Dependabot-authored or not) that changes `uv.lock`, or a
Dependabot-opened PR that a maintainer has since pushed a further commit to (that
push's run carries the maintainer as `github.actor`, not Dependabot) — still fails,
naming `AQUACAST_TOKEN` and the store it belongs in. See the `unit` job rows in the
table above for the exact step sequence.

### `dependency-safety.yml` (Plan 119)

A sibling workflow to `ci.yml`, kept separate so its trigger stays
**unconditional** on `pull_request` (no top-level `paths:` filter). `ci.yml`'s
`on:` block also fires on `push` to `main`; this gate only makes sense in a
PR-diff-against-base context, so folding it into `ci.yml` would either widen
`ci.yml`'s triggers or require a job-level `if:` — a separate file is
cleaner.

Operational shape: checks out with `fetch-depth: 0` (needs the PR base
commit for `git show <base-sha>:<path>`), then runs
`tools/dependency_safety.py`, which diffs a fixed watched-file set
(`docker-compose.yml`, `Dockerfile`, `pyproject.toml`, `uv.lock`,
`.github/workflows/ci.yml`, plus the gate's own self-policy files —
`tools/dependency_safety.py`, `.github/workflows/dependency-safety.yml`,
`.github/dependabot.yml`, `.dependency-safety-allowlist`) against the PR
base SHA and classifies the change BLOCK / REVIEW / ALLOW. If none of the watched files changed, the
script exits 0 immediately (skip-pass) — the job always reports a concrete
pass/fail, never GitHub's `Expected`/pending state, which is what makes it
safe to mark as a required check later. Policy rationale (why the gate
exists, the BLOCK/REVIEW/ALLOW criteria, the committed-allowlist override)
lives in [`security.md`](security.md) § Supply chain, per this doc's usual
split between operational topology and policy rationale.

### Local gate helper — `uv run check`

The `[project.scripts]` entry `check = "sapphire_flow.cli.check:main"`
(declared in `pyproject.toml`) provides a developer-side mirror of the CI
`lint` job's ruff steps, with an optional focused pytest pass for explicit
unit/fake paths:

~~~bash
uv run check                         # lint-only: ruff format --check, then ruff check
uv run check tests/unit/test_check.py # focused-not-full: same ruff steps, then that pytest path
~~~

It does NOT invoke `uv sync`: developers typically have a synced venv
when invoking it, and CI's lint job runs `uv sync --frozen` at the
workflow level before the ruff steps.

Focused pytest paths are deliberately narrow. They must be existing relative
paths under `tests/unit` or `tests/fakes`; traversal, symlink escapes and
flag-like arguments are rejected before any subprocess runs. This is useful
pre-push feedback only. It is not full unit, integration, Aquacast, Docker,
Trivy, Syft, wheel-only or dependency-safety validation.

`uv run check` is the developer ergonomics counterpart to the
`pre-commit` developer-tier gate (see Contributor setup and local checks above and
`docs/plans/archive/070-precommit-and-gate-parity.md` for the full design).
The CI `lint` job keeps its own standalone ruff steps; this helper does
not modify CI behaviour.

### `build-image-and-scan`

The image-build-and-scan tier added by Plan 064 sits between `integration` and `e2e`. Operational shape:

- Runs `docker build` against the multi-stage `Dockerfile`, tagging the result `sapphire-flow:ci-${{ github.sha }}` local to the runner.
- Scans the locally built image with Trivy, restructured (Plan 180) into **scan-once/derive-many** so a
  gate failure explains itself in the job log instead of printing a bare `exit code 1`:
  1. `trivy image --format json` writes one non-gating report (`ignore-unfixed: true`, all severities).
  2. `trivy convert --format table --exit-code 1` — **the gate** — renders the human-readable table
     straight to the job log (CVE id, package, installed/fixed version) from that same report, and fails
     the job on `HIGH,CRITICAL`.
  3. `trivy convert --format sarif` derives the SARIF from the same report, whether or not step 2 failed.
  4. `github/codeql-action/upload-sarif` publishes it to the GitHub Security tab, again independent of
     step 2's outcome — the failure-path run is the one an investigator actually needs to see.

  Deriving every output from one report (rather than re-scanning on the failure path) is what makes the
  printed table and the uploaded SARIF provably the same data as what failed the gate. Policy rationale
  (severity thresholds, `.trivyignore` discipline) lives in `security.md` § CVE scanning layers.
- Runs `syft` to produce a CycloneDX JSON SBOM, uploaded as the `sbom-cyclonedx` workflow artifact on every run. **Plan 309** splits this into three parts, because a GitHub 504 on the syft release URL failed this job three times in 19 minutes on 2026-09-21 while every other check, including the CVE gate, passed:
  1. **download** — `anchore/sbom-action/download-syft`, up to **3 attempts** with 4- and 6-minute waits, each `continue-on-error` and bounded by its own `timeout-minutes: 3`;
  2. **execute** — one `syft scan` step, separately bounded, with `SYFT_CHECK_FOR_APP_UPDATE=false` (the parent action sets this; the download sub-action does not, and omitting it would add an outbound update check to the step whose problem is outbound calls);
  3. **enforce** — the only step here with no `continue-on-error`. It keys on the **artifact** (present, CycloneDX, non-empty components), fails the job when it is absent or invalid, and reports **which stage actually failed** — a download fault is not a finding about the image, and saying so is the point.

  ⚠️ Every step in the chain carries `!cancelled() && steps.build-image.outcome == 'success'`. A step `if:` without a status function has an implicit `success()`, so without those guards an SBOM failure underneath an already-red CVE gate would skip every retry *and* the enforcement step. ⚠️ The per-step `timeout-minutes` are not decorative either: the **job**-level timeout cancels, which skips every `!cancelled()` step — no enforcement, no message, no upload.

  🔑 **A missing SBOM is nobody's silent problem: re-running the job is the recovery, and the person merging the PR owns invoking it.** Nothing else watches for it.
- The mandatory **Qualify deployment smoke twice** step uses the same loaded image.
  It runs the public smoke CLI twice beside an unrelated sentinel and checks cleanup
  and sentinel identity/state/content after each run. It runs after a successful
  build even if scan/SBOM failed; it cannot turn those failures green. The twenty-minute
  step fits the eighty-minute job ceiling (existing bounded work/retries about 57
  minutes plus qualification and a one-minute safe-report upload). Only curated
  `qualification.json` is uploaded; no application image, secret directories or raw
  logs. See [the administrator/developer guide](../deployment/hello-world.md).
  This is a named gate in the image job, not a separate image-exporting `e2e` job.

All steps share a runner context because images built in one GitHub Actions job are not visible to another job without an explicit image-tarball hand-off.

### Store-frame equality in tests

When a test checks persisted forecast value contents rather than API ordering, compare complete Polars frames after sorting by the full value domain key. Use exact equality with row, column and dtype checks enabled. Do not project, deduplicate, or add numeric tolerances unless the test is explicitly about such a transformation.

### Slow + live test tiers

Not every test runs in default CI. Two pytest markers partition the suite:

- **`@pytest.mark.slow`** — tests exceeding ~1 minute of wall time (full-pipeline e2e, large-fixture integration paths). Excluded from default `uv run pytest` via `pyproject.toml` `addopts`. Run by `.github/workflows/integration-nightly.yml` (nightly at 03:00 UTC, `--timeout=3600`).
- **`@pytest.mark.live` / `@pytest.mark.live_lindas` / `@pytest.mark.live_stac`** — tests that hit external APIs (MeteoSwiss STAC, BAFU LINDAS). Excluded from default CI. Run by `integration-nightly.yml` (nightly) or `live-lindas-weekly.yml` (Mondays at 06:00 UTC).

Both scheduled workflows also accept `workflow_dispatch`, so they can be fired manually via `gh workflow run` for out-of-cycle verification.

### Before major merges to main

The default `unit` + `integration` jobs catch fast-to-spot regressions. Large changes — new adapters, flow-wiring, model framework touches, or anything that could plausibly affect the slow/live paths — should run the nightly tier manually before merging:

```bash
# Fire the nightly suite against the branch currently being merged
gh workflow run integration-nightly.yml --ref <branch>
# Optionally also the weekly LINDAS schema check
gh workflow run live-lindas-weekly.yml --ref <branch>

# Watch the run
gh run watch
```

This is a convention, not a hard merge gate — branch protection does not require it. The discipline is: **if your change touches adapters, flows, or the e2e path, run the nightly manually before merging**. If it's cosmetic (docs, typo fixes, trivially-scoped refactors), the default CI is enough.

Rationale: slow/live tests take 10-30 minutes and hit rate-limited external APIs. Running them on every PR would burn runner time and external-API quota. Running them on merge to main is after-the-fact (a failure forces a revert). The manual-trigger-before-merge ritual catches regressions at the latest point where a fix is still cheap.

### live_stac test scope

`tests/integration/live/test_meteoswiss_nwp_live.py::test_fetch_and_parse_smoke`
is scoped to a 4-file smoke test (`max_files=4` on the adapter) to
stay within GitHub Actions runner limits. Its purpose is to detect
MeteoSwiss STAC endpoint drift (schema, URL format, paramId), NOT
to validate full-cycle correctness.

Full-cycle live validation happens in two places:
- **Unit tests** against committed ICON-CH2-EPS fixtures
  (`tests/unit/adapters/test_meteoswiss_nwp_real.py`).
- **Production dress rehearsals** (Plan 046 §A3 step 8).

If deeper live validation is needed (e.g., before a major adapter
change), temporarily raise `max_files` on a branch and run `gh
workflow run integration-nightly.yml --ref <branch>` per the ritual
above — revert before merging.

## Station status board

Optional read-only board (`src/sapphire_flow/dq_board/`, plan `docs/plans/2026-12-11-data-quality-tool.md`). MVP, staging host, internal network only.

- **Access control**: the board has no auth of its own. The `Caddyfile` host block `${DQ_BOARD_HOST}:${DQ_BOARD_PORT:-443}` (HTTPS, `tls internal`; default `dq-board.internal.invalid`, so inert until set; it replaced the plain-http block on 2026-12-15, port 80 for the name redirects to https) accepts only private source IPs (`remote_ip private_ranges`), only `GET`, and only the routes `/` and `/board`; everything else is 404. The proxy/IP restriction IS the control. The service has no published port and sits on `frontend` only (it reaches `api` there; `api` is on both networks), so Caddy gains no backend access.
- **Mint the reviewer token** (GET-only, tenant-bound): `docker compose exec api /entrypoint.sh python -m sapphire_flow.cli.access_tokens create-reviewer --name dq-board --tenant <tenant>`. A new reviewer token sees NO stations (scope mode `stations`, 0 grants), so the API answers 404 "Network not found" and the board shows 503: right after creating it run `docker compose exec api /entrypoint.sh python -m sapphire_flow.cli.access_tokens set-scope-mode <token-id> tenant --yes-follow-the-whole-tenant` (the board is network-wide and should follow stations added later) or `grant` stations one by one. Check with `show <token-id>` that the scope covers the stations you expect. Save the printed token (shown once) to `./secrets/dq_api_token` (root-owned; mode 600 on the mac-mini, 644 inside a 750 directory on Linux hosts, see `security.md` `./secrets/` permissions; no trailing text). The container reads it as a Docker secret file, so it is not in the compose `environment` or the image config (it is in the container process environment). The entrypoint exits non-zero if the file is unreadable or empty (root has no DAC_OVERRIDE under `cap_drop ALL`).
- **Enable**: set `DQ_NETWORK` (required), optionally `DQ_OVERNIGHT_CUTOFF_HOURS` (default 12) and `DQ_BOARD_HOST` in `.env`, then `docker compose -f docker-compose.yml -f docker-compose.dq-board.yml --profile dq-board up -d dq-board`; restart `caddy` so it loads the new host block (the base compose passes `DQ_BOARD_HOST` to the caddy service; on the mini add the macmini overlay `-f` as usual). Browse to `https://<DQ_BOARD_HOST>[:<DQ_BOARD_PORT>]/` from the internal network (name must resolve to the host; the viewing computer must trust the proxy root, `security.md` § Local human sign-in). **Existing hosts that used the plain-http route**: after pulling, (1) make sure port 443 is published (base compose does) and the local CA exists (it does once the proxy has run with the login host block), (2) restart `caddy`, (3) hand out the root once to staff computers; the old `http://` address then redirects to https. Nothing else changes while sign-in is off (no `DQ_SIGNIN_*`).
- **Verify the restriction**: after enabling, request the board from OUTSIDE the private range and confirm it is rejected (404). Do not add Caddy `trusted_proxies` without re-checking this block. Behind a load balancer, NAT or the Docker userland proxy every client may look private; then replace `private_ranges` with the actual CIDR.
- **Roll back**: `docker compose -f docker-compose.yml -f docker-compose.dq-board.yml stop dq-board` (revoke the token with the CLI `revoke` verb if it should no longer work).
- **Browser sign-in (optional, plan 2026-12-09-local-human-sign-in M4)**: set `DQ_SIGNIN_ISSUER` (`https://<KEYCLOAK_HOST>[:<port>]/realms/sapphire`, exactly the API's `SAPPHIRE_HUMAN_OIDC_ISSUER`) and `DQ_SIGNIN_API_BASE_URL` (the API origin the browser reaches); both empty = no sign-in UI. `DQ_SIGNIN_CLIENT_ID` defaults to `sapphire-dashboard`. The board's own origin must equal `SAPPHIRE_HUMAN_DASHBOARD_ORIGIN` (the realm's one redirect URI is `<origin>/`, the API's CORS origin). The board stays read-only: the page shows who is signed in and makes one GET with the bearer; the board's own data still comes from the server-side reviewer token. The browser needs a secure context (`https://` or `http://localhost`) because PKCE S256 uses `crypto.subtle`; the board host is https now, so this holds on staging. **ONE place for the address**: set `DQ_BOARD_HOST` (and `DQ_BOARD_PORT` only when not 443; leave it unset for 443, a literal `:443` would not equal the browser origin) in `.env`, then copy the interpolated lines from `.env.example` for `SAPPHIRE_HUMAN_DASHBOARD_ORIGIN`, `DQ_SIGNIN_ISSUER` and `DQ_SIGNIN_API_BASE_URL`: the API's CORS origin and the realm's redirect URI / web origin / post-logout URI (placeholder `${SAPPHIRE_HUMAN_DASHBOARD_ORIGIN}`, filled by Keycloak at the FIRST realm import only; an already-imported realm keeps its old origin, so either fix the client's URIs in the admin API or re-import into a fresh Keycloak database) cannot drift (tested with `docker compose config`). `DQ_SIGNIN_API_BASE_URL` must be https (mixed content): set `DQ_API_HOST` (+ `DQ_API_PORT`) to serve `/api/v1/*` over https through Caddy (private IPs only), or point it at the base site if that is https already. A non-443 port must be published in an untracked local override (as for `KEYCLOAK_PORT`).
- The shared entrypoint is overridden (it demands a DB password): a shell reads the secret as root, then `gosu app` drops privileges.

## Local human sign-in (Keycloak)

Optional overlay `docker-compose.keycloak.yml` (plan `docs/plans/2026-12-09-local-human-sign-in.md`, M2). Design, trust, database and backup details: `security.md` § Local human sign-in. Operational essentials:

- **Variables** (`.env`): `KEYCLOAK_HOST` (required with the overlay; dev `idp.localhost`), optional `KEYCLOAK_PORT` (default 443, absent from the issuer; set it if 443 is taken, then publish that port in an untracked local override), `KEYCLOAK_ADMIN_PORT` (loopback admin console, default 8180), `SAPPHIRE_HUMAN_DASHBOARD_ORIGIN` (required), optional `SAPPHIRE_HUMAN_OIDC_AUDIENCE` (default `sapphire-flow-api`) and `SAPPHIRE_HUMAN_REQUIRE_MFA` (overlay default `false` until M3). The base compose passes `KEYCLOAK_HOST` (default `keycloak.internal.invalid`, inert) and `KEYCLOAK_PORT` to Caddy; the Caddy host block is inert while the overlay is off.
- **Secrets**: `./secrets/keycloak_db_password`, `./secrets/keycloak_backup_db_password` (read-only dump login `sapphire_keycloak_backup`; alphanumeric only), `./secrets/keycloak_admin_password` (only the overlay references them; hosts without the overlay need neither, and `init` skips the Keycloak role and database).
- **First run**: base stack up (Caddy creates its CA) -> `scripts/idp_ca_bundle.sh` -> secrets and `.env` -> `docker compose -f docker-compose.yml [-f <host overlay>] -f docker-compose.keycloak.yml up -d` -> trust `certs/idp-ca-bundle-root.crt` on the viewing computer. `certs/` is git-ignored (the root differs per host).
- **Admin**: never through Caddy; the browser console does not work (see `security.md`). `ssh -L 8180:localhost:8180 <host>`, then `scripts/idp_admin.py --admin <name> <action>` (create-user, create-admin, set-password, disable-user, delete-user, list-users).
- **Host disk encryption (FileVault/LUKS) is REQUIRED** on any host running the overlay (raw Keycloak dump on the backups volume). Generate `keycloak_db_password` alphanumeric only. After rebuilding the CA bundle, recreate the api container. See `security.md` § Known limits of the Keycloak overlay.
- **Operations** (users, offboarding, key rotation, upgrade diff, restore with the offboarding list): `docs/runbooks/sign-in-operations.md`. Create a user: `scripts/idp_admin.py create-user <name>` (prints the id = `sub`); then `hydrologists create/link-identity/grant` with `--issuer https://<KEYCLOAK_HOST>[:<port>]/realms/sapphire --subject <user id>`.
- **Audit export** (Administrator plan A3): hourly cron on the host runs `scripts/export-admin-audit.sh` (`AUDIT_EXPORT_DEST` rsync target on another machine, optional `COMPOSE_ARGS` for the `-f` set); it execs into `prefect-worker-backup`. Recovery point: up to 1 hour. Replay steps: runbook section 6.
- **Roll back**: `docker compose -f docker-compose.yml -f docker-compose.keycloak.yml stop keycloak`, drop the overlay `-f` and the `SAPPHIRE_HUMAN_OIDC_*` values; the `keycloak` database stays (dumped by the backup job while the overlay env is set).
- **Nepal cloud host** (`Caddyfile.nepal`): public domain forwards only the GET read list (`@public_read`, deny by default; the alerts route is private, latest-published and the two forecast-publications reads are public for the forecast dashboard (owner 2026-12-18), request log without headers or query); the sign-in, board and private-API hosts answer only Tailscale addresses (100.64.0.0/10, fd7a:115c:a1e0::/48; the sign-in host also Docker 172.16.0.0/12 for the API's key fetch). A new API route is private until added to `@public_read` and to `tests/unit/deploy/test_compose_nepal_cloud.py`. Tailscale must be installed on the host first (`docs/runbooks/sign-in-operations.md`).
- `PUBLIC CONNECT` on database `sapphire` is revoked on every host by the bootstrap (explicit grants for all service roles; matrix test).

## Config overlays

A deployment can run from `main` with small config variants (staging subsets, per-region tweaks) without forking a branch. One base `config.toml` stays canonical; overlays patch only the keys they need; all loaders consume the merged result through a shared helper.

### Mechanism

- **Base file**: `config.toml` (pointed at by `SAPPHIRE_CONFIG`). Absolute path in Docker/production.
- **Overlay files**: zero or more TOML files listed in `SAPPHIRE_CONFIG_OVERLAY`, comma-separated. Paths applied left-to-right; rightmost wins on key collisions. Absolute paths in Docker/production.
- **Merge helper**: `load_merged_toml` in `src/sapphire_flow/config/_overlay.py`. All config loaders (`load_config`, `load_onboarding_config`, `load_qc_rules`, `load_forecast_qc_rules`, plus the adapter-endpoint read in `flows/ingest_observations.py`) route through this helper, so no loader sees an overlay-less view.
- **No overlay**: `SAPPHIRE_CONFIG_OVERLAY` unset or empty → identical behaviour to reading the base alone.

### Directory convention

- `config/overlays/*.toml` — version-controlled canonical overlays shared across operators (e.g. `staging-5-stations.toml`).
- `config/overlays/local/*.toml` — gitignored operator-only tweaks (ad-hoc debugging, per-host overrides). `.gitkeep` preserves the directory.

### Merge semantics

The last TOML document declaring `[aquacast_models]` supplies that entire
section. An empty table clears an earlier selection. Operators mount approved
YAML read-only in the model consumers and retain private copies by digest for
forecast restoration. See [AquaCast deployment configuration](../operations/aquacast-deployment-config.md)
for the cutover and protected backup procedure.

- **Dicts** deep-merge recursively — keys absent from the overlay inherit the base value.
- **Lists replace wholesale** — no append. An overlay that sets `basin_ids = ["2004", "2009"]` fully replaces the base's list; there is no way to extend the base list through an overlay. This applies to TOML array-of-tables (`[[danger_levels]]`, `[[seasons]]`) as well.
- Validation runs on the merged result via existing Pydantic models; overlays are not separately schema-checked.

### Failure mode

A missing overlay file raises `FileNotFoundError` at startup. There is no silent fallback to the base alone — a staging deployment with a typoed overlay path fails loud rather than silently running against the full operational config.

### Docker Compose pattern

Compose overlays select config overlays. `docker-compose.staging.yml` bind-mounts `config/overlays/staging-5-stations.toml` and sets `SAPPHIRE_CONFIG_OVERLAY` on the services that read config (`prefect-worker`, `prefect-worker-ingest`, `api`, `init`). `docker-compose.nepal-cloud.yml` (Plan 511) does the same for `nepal-cloud.toml` on all four services, sets `SAPPHIRE_SKIP_DEPLOYMENTS` on `init` (a comma-separated list of deployment names `register_deployments` does not register; an unknown name is an error; `SAPPHIRE_ONLY_DEPLOYMENTS` is the inverse allowlist, rejected together with the skip list, and `SAPPHIRE_FLOW_SOURCE_ROOT` overrides the default `/app` flow source path for sandbox registration; none of the three is set by default compose), and gives Caddy `SAPPHIRE_DOMAIN` and `Caddyfile.nepal`. `docker-compose.macmini.yml` likewise passes `mac-mini.toml` to `init` (Plan 513): that overlay declares `[tenants.chwrr]`, which the `init` tenant step creates — an overlay-less `init` on a host that declares tenants would silently skip them. The ingest worker must be included: without the overlay block its `SAPPHIRE_CONFIG_OVERLAY` is simply unset, `_resolve_overlay_paths()` returns `[]`, and the worker silently falls back to the base config and queries the wrong station set (all stations instead of the 5-station subset) — no crash. This is distinct from the `FileNotFoundError` failure mode above, which fires only when the env var IS set but the TOML bind mount is absent; both are prevented by adding the overlay block. Operators run:

```
docker compose -f docker-compose.yml -f docker-compose.staging.yml up
```

### Minimal example

Overlay (`config/overlays/staging-5-stations.toml`):

```toml
# Trim onboarding to the 5-station A1 subset; base's data_source is preserved.
[onboarding]
basin_ids = ["2004", "2009", "2033", "2085", "2091"]
```

Selection (outside Docker):

```
SAPPHIRE_CONFIG=config.toml \
SAPPHIRE_CONFIG_OVERLAY=config/overlays/staging-5-stations.toml \
uv run python -m sapphire_flow.cli.register_deployments
```

## Docker Desktop must be running (mac-mini)

Everything on the mini depends on Docker Desktop being up: containers restart by
themselves (`restart: unless-stopped`) only while the engine runs, and
`start-sapphire.sh` waits for Docker but never starts it. Docker Desktop's own
"Start Docker Desktop when you sign in" setting is not reliable on its own: on
2026-12-15 it was found off (`AutoStart: false` in
`~/Library/Group Containers/group.com.docker/settings-store.json`) after the app
had auto-updated on 2026-11-19, and the settings file is rewritten on every start.

`scripts/launchd/ensure-docker-desktop.sh` (agent
`ch.hydrosolutions.sapphire-docker-ensure`, at load and every 5 minutes) opens
Docker Desktop in the background when `docker info` fails and the app is not
running. If the app is running but the engine is silent it only logs: a starting
or hung engine is left alone. It does not alert on a silent engine; `watchdog.py` already posts
"health check FAILED ... unreachable" to Slack when the API stops answering.
Log: `~/Library/Logs/sapphire-docker-ensure.log`. It is installed by hand (copy the plist to `~/Library/LaunchAgents`, `launchctl bootstrap gui/$(id -u) <plist>`), like the recap probe, so it stays out of `install-launchd.sh` and the watchdog's monitored-label list; a failed start (exit 1) shows only in its log. To stop Docker on purpose (maintenance, a manual update), first `launchctl bootout gui/$(id -u)/ch.hydrosolutions.sapphire-docker-ensure`, or the agent reopens it within 5 minutes. Restart by hand:
`docker desktop restart` (about 3 minutes, containers return by themselves).

After any Docker Desktop update on the mini, confirm `AutoStart` is still `true`
and that `launchctl list | grep docker-ensure` shows the agent. Prerequisite: the
mini auto-logs in as `sapphire` (LaunchAgents only run in a logged-in session).

## Host-level Docker image / build-cache prune (mac-mini, Plan 105 D3)

A weekly launchd job on the mac-mini prunes accumulated Docker images and build
cache that grow unbounded from version-bump rebuilds (~1.9 GB per bump). This is a
**host-level** job — it is NOT a Prefect flow, because running `docker image prune`
from a Prefect worker would require mounting the Docker socket into the container
(a container-escape surface, forbidden by `docs/standards/security.md`).

### Files

| File | Purpose |
|------|---------|
| `scripts/launchd/prune-docker.sh` | Main script: reads `docker system df --format '{{json .}}'`, parses Images and Build Cache reclaimable figures, then prunes images (≥ 1 GB reclaimable) and runs `docker builder prune -f` (≥ 1 GB reclaimable) independently. Image pruning enumerates candidates itself rather than calling `docker image prune -a -f`, so rollback anchors can be spared — see **Rollback-anchor protection** below |
| `scripts/launchd/ch.hydrosolutions.sapphire-docker-prune.plist` | launchd agent — label `ch.hydrosolutions.sapphire-docker-prune`, weekly `StartCalendarInterval` (Sunday 04:00 local) |
| `scripts/launchd/install-launchd.sh` | Updated to include the new plist in the `PLISTS=(...)` array (alongside `ch.hydrosolutions.sapphire.plist` and `ch.hydrosolutions.sapphire-watchdog.plist`) |

### Rollback-anchor protection

Images whose **tag** matches `PROTECT_RE` (default `^rollback($|-)`) are never
pruned. Rollback anchors — e.g. `sapphire-flow:rollback-backup` — are unreferenced
by design: no container runs them, so a blanket `docker image prune -a -f` deletes
them, and reproducing a prior version then needs a rebuild at a commit that may no
longer be checked out.

This cannot be a docker-side filter: `docker image prune` accepts only `until=` and
`label=`, neither of which matches a tag name, and tagging an existing image cannot
add a label. The script therefore enumerates candidates itself:

- **Use is keyed on the immutable image ID**, never on the reference a container was
  created from. Those differ for digest-pinned images (this repo pins postgis by
  `@sha256`), implicit `latest`, containers created by ID, and alternate tags on one
  image. Comparing references would `rmi` a second tag of an in-use image, which
  `prune -a` would have preserved. The in-use set is `docker ps -aq` piped through
  `docker inspect -f '{{.Image}}'`, so exited containers still pin.
- **The pattern is matched against the tag only**, so a repository named
  `rollback/...` is not silently protected.
- **Every inventory step fails closed.** If listing containers, resolving their image
  IDs, or enumerating images fails, the prune is skipped entirely — an empty in-use
  set caused by a daemon error would otherwise mean "nothing is in use".
- Unprotected, unused references are removed by name, then `docker image prune -f`
  reclaims dangling layers.
- **Untagged rows are never removed by name.** Docker emits `repo:<none>` for an
  image that kept a repository but lost its tag (this host carries `caddy:<none>`
  and `prefecthq/prefect:<none>`), and `docker rmi repo:<none>` targets a reference
  that does not exist — it always fails, and would inflate the failure count into a
  false non-zero exit. Those rows are left to the dangling prune. *Known limitation:*
  under the containerd image store a non-`-a` prune may not reclaim them, so this is
  not fully equivalent to `docker image prune -a` for that class.

Removal failures are counted, logged per image, and surfaced: the script exits
non-zero if any `rmi`, the dangling prune, or the build-cache prune failed, so a run
that reclaimed nothing cannot look like a clean weekly prune in launchd's records.

Override with `PRUNE_PROTECT_RE` to widen or narrow the protected set; an invalid
pattern aborts the prune rather than failing open.

### Stack-up guard

Image pruning removes all unprotected images not referenced by a container —
including the current `sapphire-flow:${VERSION}` tag if the stack is down. The script
therefore checks that the stack is running before pruning:

```bash
if ! docker ps --format '{{.Names}}' 2>/dev/null | grep -Eq '^sapphire_flow-'; then
    log 'stack not running or daemon unreachable — skipping prune'
    exit 0
fi
```

Plain `docker ps` (not `docker compose ps`) is used because the launchd job runs from
`scripts/launchd/` which has no `docker-compose.yml`; the compose form would always
find no project and skip every run. If the Docker daemon is unreachable, `docker ps`
exits non-zero, the `if !` condition is true, and the script exits cleanly (safe).

### Upgrade runbook note

After any operation that prunes images (weekly cron or a manual `docker system prune`),
always restart the stack with:

```bash
docker compose up -d --build
```

A bare `docker compose up -d` (no `--build`) attempts to reuse the cached image. If
the prune removed it, `up -d` will error or silently pull a different version. The
`--build` flag ensures the current version is rebuilt from the Dockerfile before
starting. This note applies equally to the upgrade procedure in § Upgrade procedure
above — step 4 (`docker compose up -d`) should be `docker compose up -d --build`
after any host-level image prune.

Because the builders clone private dependencies, a whole-stack `--build`
invocation needs both `RECAP_DG_CLIENT_TOKEN` and `AQUACAST_TOKEN` exported
first, as in § Upgrade procedure step 0. Compose supplies env-sourced
BuildKit secrets: recap to all five building services, aquacast only to
`prefect-worker`. Rebuild both tags before migrations; no manual
`docker build --secret ...` is needed.

### Registration

Run `scripts/launchd/install-launchd.sh` once (or re-run after plist changes) to
register all three launchd agents — the installer is idempotent.

## Mac-mini deploy runbook

The executable procedure for a mac-mini staging deploy — rollback anchor, the both-overlays
requirement, `.env` VERSION, and the acceptance checks — lives in
[`../operations/mac-mini-deploy-runbook.md`](../operations/mac-mini-deploy-runbook.md). It was
written against the 2026-08-20 `0.1.758 -> 0.1.775` deploy and records the traps this host has
actually hit, including that the running version must be read from INSIDE the container because
`docker compose ps` reports the image tag, not the code.

## Host-level watchdog

Independent of Docker and Prefect. A cron job on the host VM:

```bash
# /etc/cron.d/sapphire-watchdog
*/5 * * * * root curl -sf http://localhost:8000/api/v1/health || /opt/sapphire/scripts/alert.sh "SAPPHIRE health check failed"
```

`alert.sh` sends a notification (email or SMS) directly using system tools (`sendmail`, `curl` to SMS API). This is the last-resort alerting mechanism — it works even when Docker, Prefect, and the application are all down (as long as the VM is up). See architecture-context.md § Backup and disaster recovery for the health endpoint specification.

> The launchd-based mac-mini watchdog (`sapphire_flow.ops.watchdog`, § Host-level watchdog operational
> details elsewhere in this doc / `docs/operations/`) is the REALIZED implementation — the cron
> sketch above is the general-VM-deployment design intent. Both share the same `/health` +
> `/health/detail` contract described below.

**Plan 163 — dead-man's switch:** the launchd watchdog answers "who watches the watchdog" — a
LaunchAgent dies with the login session, and a dead watchdog produces the same silence as a healthy
one. After every tick that completes and persists its state, the watchdog POSTs an empty heartbeat to
an off-box URL read from the HOST secret file `./secrets/deadman_url` (chmod 600, same convention as
`slack_webhook_url`/`health_probe_token`; missing/empty/unreadable/undecodable ⇒ no ping, no error).
The external provider (Healthchecks.io) alerts through Slack + email when the heartbeat stops arriving
— independent of the mini and of Docker/Prefect. A ping means "the tick ran," not "the stack is
healthy": an unhealthy stack still pings, and only a tick that raises before persisting withholds the
heartbeat. See `docs/plans/archive/163-watchdog-deadman-and-http-hardening.md` and
`docs/deployment/mac-mini-staging.md` § Dead-man's switch isn't pinging.

**Plan 199 T1 — free-disk-space alert** (salvaged from the never-merged Plan 158 D14): the watchdog
also checks free space on the disk containing `/` (`config.disk_path`), alerting when it drops below
**5% of that same volume's total capacity** (`DISK_FREE_THRESHOLD_PCT`, Plan 199 D1) — deliberately
NOT an absolute byte count, so the rule travels to any host regardless of disk size. `free` and `total`
come from one `shutil.disk_usage()` call so the ratio is never computed across two different instants.
Same transition-latched shape as the Plan 194 backup-device check (`_disk_notification_kind` mirrors
`_backup_device_notification_kind`): alerts only on TRANSITION (`disk space LOW` / `... RECOVERED`),
never every tick, with its own persisted counter (`consecutive_disk_low_ticks`) and pending-notification
kind (`disk_notification_pending`) — independent of every other check, so a simultaneous disk-low and
backup-device-unverified tick alerts on both, not one swallowing the other. The alert message reports
both the percentage and the underlying bytes (e.g. "4.1% free (152 GB of 3654 GB)") since the percentage
alone is not actionable. See `docs/plans/archive/199-salvage-plan-158.md`.

## Access-token pepper + probe-token rotation (Plan 147 Slice C, REALIZED)

Two host/Docker secrets `/health/detail`-auth introduces:

| Secret | Where | Purpose |
|---|---|---|
| `access_token_pepper` | Docker secret, `./secrets/access_token_pepper`, mounted ONLY into the `api` service | HMAC-SHA-256 pepper for `access_tokens.token_hash` (R1). The API/token-CLI fail closed (refuse to boot/run) without it. |
| `health_probe_token` | HOST secret file, `./secrets/health_probe_token` (chmod 600) — NOT a Docker/Compose mount | An `admin`-scoped access-token raw key. Read directly by the launchd watchdog host process (`ops/watchdog.py:read_probe_token`, same convention as `./secrets/slack_webhook_url`) and sent as `Authorization: Bearer <token>` on all three freshness probes (the two BAFU checks plus, as of **Plan 116**, the forecast-production `forecast_freshness` check) against the now-authenticated `/health/detail`. |

### First deploy

1. `openssl rand -base64 32 > ./secrets/access_token_pepper` (or the `~/.config/sapphire-flow/secrets/` dev path — § Secrets management § Development in `security.md`).
2. `docker compose up -d --build` (the API will refuse to start without the pepper).
3. `docker compose exec api /entrypoint.sh python -m sapphire_flow.cli.access_tokens create-admin --name "watchdog-probe"` — prints the raw key ONCE. (The `/entrypoint.sh` wrapper is required — `docker compose exec` bypasses the ENTRYPOINT, so `DATABASE_URL` is otherwise unset and the CLI errors.)
4. `printf '%s' '<raw-key>' > ./secrets/health_probe_token && chmod 600 ./secrets/health_probe_token` on the watchdog host (the mac-mini itself for the current deployment — same filesystem as `./secrets/slack_webhook_url`).
5. Restart/re-trigger the watchdog launchd agent (or wait for its next 5-min tick) — `read_probe_token` picks up the file with no code change. The launchd plist (and `watchdog.sh`) pass `--probe-token-path ./secrets/health_probe_token` explicitly, resolved against the agent's `WorkingDirectory`.

### Pepper rotation (all-token-reissue — v1.0 has no dual-pepper support)

Because the v1.0 key set is small (a handful of Nepal/Swiss consumer, reviewer and admin keys):

1. Generate a new pepper: `openssl rand -base64 32 > ./secrets/access_token_pepper.new`.
2. `docker compose exec api /entrypoint.sh python -m sapphire_flow.cli.access_tokens list` — record every active token's name/role/tenant/scope_mode for re-creation. For a `'tenant'`-mode token, `show` additionally confirms it (`list`'s `scope=N station(s)` line is the SAME for either mode — it does not distinguish them on its own).
3. Swap the pepper file (`mv ./secrets/access_token_pepper.new ./secrets/access_token_pepper`) and `docker compose up -d --build api` to pick it up.
4. For every token recorded in step 2: `revoke` the old id, then `create`/`create-reviewer`/`create-admin` (by its role — `consumer`/`reviewer`/`admin`) a replacement with the same name/role/tenant/station scope. A token recorded as `'tenant'`-mode needs ONE extra step here (Plan 215 T6) — the new token is born in `'stations'` mode (no `--scope-mode` flag on `create`/`create-reviewer`), so re-run `set-scope-mode <new-token-id> tenant --yes-follow-the-whole-tenant` on it; this is a materially SMALLER step than re-materializing a `'stations'`-mode token's grant list, since it needs no per-station arguments at all. Distribute the new raw keys to consumers — and each reviewer key to its dashboard's server-side configuration — out of band.
5. Re-run step 4's watchdog admin token through the "First deploy" steps 3-5 above (the watchdog's probe token is itself an access token and must be reissued too — an admin token is always `'stations'`-mode, so this step never needs the extra `set-scope-mode` call).

The `pepper_version` column on `access_tokens` is the forward hook for a v1.x zero-downtime
dual-pepper rotation (validate against `{current, previous}` keyed by the row's `pepper_version`, then
lazily re-hash) — not implemented in v1.0.

### Probe-token rotation (independent of the pepper)

If only the watchdog's own admin token needs rotating (compromise suspected, routine hygiene):
`revoke` the old token id, `create-admin` a new one, overwrite `./secrets/health_probe_token`
(chmod 600), no pepper change needed.

### Station scope management (Plan 215 T1/T2/T6, REALIZED)

Widening or narrowing a live consumer or reviewer token's scope no longer needs raw SQL, and no
longer needs a reissue (which would change the token value and every consumer would 401 in the gap).
Every command below acts on `reviewer` tokens (Plan 401) exactly as on `consumer` tokens; only admin
tokens are refused. A reviewer token is issued with `create-reviewer --name <label> --tenant <code>
[--station <uuid> ...]` (same runner as below; `--tenant` is required). All four
commands run the same way as `create`/`list`/`revoke` (§ First deploy above) — via
`docker compose exec api /entrypoint.sh python -m sapphire_flow.cli.access_tokens <command> ...`:

| Command | Effect |
|---|---|
| `show <token-id>` | Read-only. Prints name/role/tenant/status/expiry/`scope_mode`, and — for a `'stations'`-mode token — one line per in-scope station carrying BOTH its UUID and its `network/code` (the actually-unique pair), so the output round-trips straight back into `grant`/`revoke-station`. For a `'tenant'`-mode token it labels the listing as derived at load time, not a materialised grant list. |
| `grant <token-id> <station-id>` | Widens a `'stations'`-mode token's scope by one station (UUID). Idempotent — granting an already-granted station is a no-op. Refuses an admin token and a `'tenant'`-mode token (the latter's scope already follows the whole tenant; there is nothing to add). |
| `revoke-station <token-id> <station-id>` | Narrows a `'stations'`-mode token's scope by one station. Idempotent — revoking a station already out of scope succeeds and says so, rather than claiming a change that did not happen. Same admin/`'tenant'`-mode refusals as `grant`. |
| `set-scope-mode <token-id> {stations\|tenant}` | Changes `scope_mode`. Switching TO `tenant` requires an explicit `--yes-follow-the-whole-tenant` flag (it prints the station count the token will follow first) and DELETES the token's now-obsolete `access_token_stations` grant rows in the same transaction as the mode flip — those rows would otherwise silently drift out of sync with what the tenant-derived scope actually resolves to. Switching FROM `tenant` back to `stations` does **not** snapshot the tenant back into grants — the token's scope goes to **empty** and the command says so; re-grant with `grant`. Refuses an admin token (mirrored by the DB CHECK `ck_access_tokens_tenant_mode_is_consumer` — despite its name it admits tenant mode for `consumer` and `reviewer` rows since migration `0061` — which makes a tenant-mode admin row structurally unrepresentable even outside the CLI). |

Every write among the four (`grant`/`revoke-station`/`set-scope-mode`) appends one `audit_log` row
(`API_KEY_SCOPE_CHANGED`) in the SAME transaction as its write — a failed audit insert rolls back
the whole change, matching the `create`/`revoke` atomicity rule (`cli/access_tokens.py` module
docstring). None of the four print a token's raw value or hash.

**When to reach for `'tenant'` mode over per-station `grant`s**: a token whose intended scope is
"every station this tenant currently has, and every station it gets in the future" is a `'tenant'`-mode
token, set once via `set-scope-mode ... tenant`, never touched again. A token whose scope is a
deliberately curated subset (an external partner, a narrower internal consumer) stays `'stations'`-mode
and is edited with `grant`/`revoke-station` as that subset changes. `'tenant'` mode is unfiltered by
`network`/`station_kind` — it is not "every BAFU river station", it is "every station in the tenant" —
so it widens what the token can read through the endpoints with no eligibility filter
(`api_stations`/`api_forecasts`/`api_alerts`); weigh that against the operational cost of a forgotten
per-station grant before choosing it (see `security.md` § v1.0 headless subset, "Scope contract
narrowed to the station axis only for v1.0").

**A dashboard token may use `'tenant'` mode only
when every station in its tenant belongs to that dashboard's client** (Plan 401 D4). A token is bound
to one tenant for life and cannot span or change tenants (`grant` refuses a station from another
tenant). Until the rule holds, the token stays in `'stations'` mode with an explicit station list — in
particular the Swiss dashboard's token (tenant `sapphire`) stays in `'stations'` mode while any
non-Swiss station remains in `sapphire`. The Nepal dashboard's token binds to the DHM tenant only.

## DB role bootstrap (Plan 147 Slice D, REALIZED)

Daily evaluation requires migration `0072` followed by the matching role bootstrap.
The bootstrap grants worker claim/finalization column writes on
`daily_forecast_attempts`; API access remains SELECT-only. It does not authorize
recovery or grant writes to protected scientific or lineage data. Re-running it
also removes stale daily ledger column ACLs. This schema/grant requirement is not
permission to deploy or activate daily schedules.


Plan 341 T1 extends this bootstrap after migration 0062: `sapphire_api` may
read the three human identity/grant tables and use their limited insert,
update and delete grants for the operator CLI. `sapphire_worker`'s broad
SELECT is explicitly revoked on all three tables after the broad grant on
every bootstrap run, including a repeated run after an in-place upgrade.
The API Compose environment carries the optional OIDC issuer, audience, JWKS
URL, algorithm, MFA claim values and exact dashboard origin. All remain empty
on the Mac mini; an empty set leaves human auth disabled. This does not enable
CHWRR publication, which remains subject to Plans 340/341/342 activation gates.

The app no longer runs as the Postgres bootstrap superuser. Two least-privilege roles —
`sapphire_api` and `sapphire_worker` — are created (or updated) by `docker/bootstrap-roles.sh`, run
by the `init` service as the DB owner, immediately after `alembic upgrade head`
(`docker-compose.yml`). The bootstrap is **idempotent**: it re-runs on every `init` invocation
(fresh volume AND in-place upgrade both converge to the same roles/grants), and re-running it with a
changed password picks up the rotation. See `docker/bootstrap-roles.sql` for the exact grant matrix
and `conventions.md` § Service users for the human-readable table.

Three DB password secrets exist, one per credential tier:

**Plan 341 T2 publication health role:** `sapphire_publication_health` is
bootstrapped `NOLOGIN` with only `protected_backup_health` write,
per-forecast proof read/insert and publication-decision read rights. Existing deployments need no new
secret. At DHM activation, the operator sets a dedicated LOGIN/password and
stores its full `postgresql+psycopg://` URL in an owner-only host file outside
Compose. The host `evidence_backup_host backup|health` command accepts
`--health-database-url-file` and `--retention-ready`; it verifies the
protected target and writes the derived health row. The API and workers never
receive that URL, and a missing health row blocks publish. Bootstrap
reconverges grants on each deploy without resetting an activated login.
The Mac mini has no separate protected target, so keep the health role
unactivated there. Plan 341 T2b adds proof for every pending published ID;
do not enable CHWRR publication after T2 alone. Migrations 0063–0064 are additive;
the prior image can read existing forecast tables during rollback, but the
publication switch must remain off if rolling back to a prior image.

| Secret | Where | Purpose |
|---|---|---|
| `db_password` | Docker secret, `./secrets/db_password`, mounted into `postgres`, `prefect-server`, and `init` ONLY | The owner/migration superuser password (`${DB_USER:-sapphire}`). `init` uses it to run `alembic upgrade head` and the role-bootstrap SQL; `prefect-server` uses it against the separate `prefect` database (unchanged by this slice — `sapphire_prefect` residual, see `security.md` § Least-privilege DB roles). |
| `sapphire_api_db_password` | Docker secret, `./secrets/sapphire_api_db_password`, mounted into `api` AND `init` (`init` needs it to bootstrap/rotate the role's password) | The `sapphire_api` role's password. |
| `sapphire_worker_db_password` | Docker secret, `./secrets/sapphire_worker_db_password`, mounted into `prefect-worker`/`prefect-worker-ingest` AND `init` | The `sapphire_worker` role's password. |
| `sapphire_operator_db_password` | **Optional, overlay-only** (Plan 510): `docker-compose.operator.yml` declares `./secrets/sapphire_operator_db_password` and mounts it into `init` and the `operator` service ONLY; absent from the base file | The `sapphire_operator` role's password. Without the overlay the role exists but has no login. |

Each service's `DATABASE_URL_TEMPLATE` (docker-compose.yml) names its own role
(`sapphire_api@postgres/sapphire`, `sapphire_worker@postgres/sapphire`, or the owner for `init`), and
`DB_PASSWORD_SECRET` tells `docker/entrypoint.sh` which secret file to read when constructing
`DATABASE_URL` — the generalization from a single hard-coded `/run/secrets/db_password` (pre-Slice-D)
to a per-service named secret, so no app container can reconstruct the owner password from its own
mounts.

### First deploy

1. Deliver all five current runtime files using the
   [secrets bootstrap](../secrets-bootstrap.md), including the backup-role password
   and API pepper. Use independent URL-safe DB passwords and permissions that the
   actual readers can use; the old two-file/base64 instructions were incomplete.
2. Follow the host's reviewed complete Compose recipe and release procedure.
   Normal `init` runs migrations, bootstraps scoped roles and registers deployments.
   A bare `up` command does not establish the paused-installation contract.
3. Verify the scoped API, worker and backup roles and grants using the host's
   acceptance checks. For a new generic installation, start with the
   [persistent installer](../deployment/profile-installation.md). Explicit install
   and retained verify/stop/start are implemented. Require matching hosted
   qualification and consult that guide's tested release/host combination and
   restart limits. Existing deployments keep their current runbooks.

### Scoped-password rotation

Because the bootstrap is idempotent and keyed off the secret file's current contents:

1. Generate a new password: `openssl rand -base64 32 >
   ./secrets/sapphire_api_db_password.new` (or the worker equivalent).
2. Swap the file: `mv ./secrets/sapphire_api_db_password.new ./secrets/sapphire_api_db_password`.
3. `docker compose run --rm init` — re-runs `alembic upgrade head` (a no-op if already at head) then
   the role bootstrap, which `ALTER ROLE ... PASSWORD`s the role to match the new secret.
4. `docker compose up -d --build api` (or the worker services) — the service picks up the new
   password on restart. The owner (`db_password`) is untouched by this rotation.

### Existing-volume upgrade (a database deployed BEFORE Plan 147 Slice D)

No special procedure — the standard upgrade procedure (§ Upgrade procedure above) already runs
`init` on every deploy, and `docker/bootstrap-roles.sh` is idempotent regardless of whether the two
scoped roles already exist. Generate the two new secret files (§ First deploy above) before the next
`docker compose up -d --build`/`docker compose run --rm --build init` — the bootstrap fails closed
(non-zero exit, migrations already applied but roles not yet granted) if either secret file is
missing, rather than silently skipping the role bootstrap.

A grant added to `docker/bootstrap-roles.sql` alone (for example `INSERT ON model_artifact_warm_start
TO sapphire_worker`) needs no migration and takes effect on a live database only when `init` re-runs
the bootstrap, i.e. on the next deploy that runs `init`; merging the change does not alter running
databases.

### Operator role for delivery replacement (Plan 510)

Three levels of database identity: the owner (deploy: migrations, this bootstrap, declared tenants), the
runtime roles, and `sapphire_operator` for the rare CHWRR delivery replacement. `init` always creates the
operator role `NOLOGIN`; the bootstrap grants it table privileges only while migration `0067`'s guard
triggers exist and are enabled (`security.md` § Three levels of database identity has the grants, the guard
and its stated limits). The base compose file is unchanged; nothing below is needed on a deployment that
never imports a delivery. The same role also runs `cli/import_manual_stage` (Plan 545 M0); its grants on
`manual_stage_readings` sit in the same `operator_guard_ok` block (`security.md` has the list). The bootstrap tolerates a database
below `0103`: it expects the three manual-stage guard triggers (13 in all) and grants on `manual_stage_readings`
only while that table exists. Downgrade only with imports and ingest stopped (the downgrade fails after a 5 s lock
wait rather than deadlocking with a running import).
Migration `0104` (level corrections, Plan 545 M1) adds three more guard triggers on `level_corrections` (16 in all;
the bootstrap expects 10 + 3 while `manual_stage_readings` exists + 3 while `level_corrections` exists, and guards
its grants with `to_regclass`) and the operator grants `SELECT, INSERT` plus `UPDATE (valid_to, ended_by, ended_at, end_reason)` on it; the same
downgrade caveats as `0103` apply.
Migration `0105` (CHWRR daily-discharge reference, Plan 545 M0b) adds two guard triggers on
`reference_daily_discharge` (insert and truncate only; the table is insert-only, so no update guard) and two more on
`reference_discharge_deliveries` (20 in all): the bootstrap expects 10 + 3 + 3 + 4 while the respective tables exist (each `to_regclass`-guarded) and grants the operator
`SELECT, INSERT` on both. `cli/import_reference_discharge` is the writer; same downgrade caveats as `0103`.
Migration `0111` (gauge-link zero points, plan M2a) adds six guard triggers, three each on `gauge_locations` and
`gauge_zero_points` (26 in all; two guard functions, 8 in all): the bootstrap expects 10 + 3 + 3 + 4 + 6, the last six
while `operator_guard_gauge_zero_point_row()` exists (the tables belong to `0109` and outlive a downgrade of `0111`),
and grants the operator `SELECT, INSERT` on both tables plus `UPDATE` on `gauge_zero_points` only (never on
`gauge_locations`; no DELETE or TRUNCATE). `cli/gauge_zero_points` is the writer. The downgrade revokes those grants before dropping the guards.

**Every bootstrap ends open operator sessions.** When the bootstrap SQL runs (after the wrapper's variable/secret checks and the preceding migrations succeeded), its first step terminates the role's backends (their locks — even an open `ALTER ROLE ... PASSWORD` or `LOCK TABLE` — cannot block it), commits `NOLOGIN` and the privilege revocations under a short lock timeout with up to three retry rounds (if the role still cannot be neutralised `init` aborts with a clear error, the one case where aborting is right), then terminates the role's backends twice with a short bounded wait (a session that survives only raises a WARNING; its privileges are already revoked), and removes any large object the operator owns (`lo_unlink`; `lo_*` stays PUBLIC for other roles). An in-flight import therefore rolls back atomically, so schedule imports outside deploys; deploys stop workers first. Login returns at the end of `init` only when the overlay secret is present.

**Activation.** On the host: `openssl rand -base64 32 > ./secrets/sapphire_operator_db_password`
(`chmod 600`), then deploy with the overlay so `init` reads it:

```sh
docker compose -f docker-compose.yml -f docker-compose.macmini.yml -f docker-compose.operator.yml up -d
```

Keep the host overlay (`-f docker-compose.macmini.yml`) in the command: `init` needs its own overlay for the
declared tenants (Plan 513) as well as the operator secret. `init` sets `LOGIN` and the password only when
`SAPPHIRE_OPERATOR_DB_PASSWORD_FILE` names a readable non-empty file; a set-but-missing or empty file leaves
the role without login and prints a note on stderr.

**Running a command.** Restricted delivery files stay outside the checkout; name the directory on the host
and run the `operator` service (no Postgres port is published, so this runs on the host):

```sh
export SAPPHIRE_DHM_DELIVERY_DIR=/absolute/path/to/restricted-delivery   # outside the checkout, owner-only
docker compose -f docker-compose.yml -f docker-compose.macmini.yml -f docker-compose.operator.yml \
    run --rm operator replace --tenant chwrr --input-dir /data/dhm-delivery --dry-run
```

The service mounts the delivery directory read-only at `/data/dhm-delivery`, selects only
`config/overlays/chwrr-import.toml` (the import rejects more than one overlay) and mounts the base config and
`tests/fixtures/dhm/stations.toml` (the image ships neither `config/overlays` nor `tests/`). `stations` and
`qc` take `--tenant chwrr` and `--dry-run` too. Per-person identity is deferred to v1.x.

**Rotation.** Replace the secret file and re-run `init` with the overlay
(`docker compose ... -f docker-compose.operator.yml run --rm init`).

**Revocation has two parts.**

1. *Deploy without the overlay.* The bootstrap sets `NOLOGIN` again and, like every bootstrap, terminates the
   role's open sessions (an in-flight import rolls back), so it stops new AND open connections once `init`
   reaches the bootstrap SQL. A forgotten overlay looks exactly like a revoke.
2. *Emergency, independent of `init`* (a failing tenant declaration can stop `init` before the role bootstrap
   runs). As the owner, in `psql` against the `sapphire` database:

Terminate FIRST: an operator transaction (for instance an open `ALTER ROLE ... PASSWORD`) can block the
`ALTER ROLE ... NOLOGIN` itself, and its locks disappear only with its session.

```sql
SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'sapphire_operator';
ALTER ROLE sapphire_operator NOLOGIN;
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM sapphire_operator;
REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM sapphire_operator;
-- again: catches a session that connected before NOLOGIN committed
SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'sapphire_operator';
-- verify: must return f
SELECT (SELECT rolcanlogin FROM pg_roles WHERE rolname = 'sapphire_operator')
    OR EXISTS (SELECT 1 FROM pg_stat_activity WHERE usename = 'sapphire_operator');
```

Also **replace the secret file** (`openssl rand -base64 32 > ./secrets/sapphire_operator_db_password`) if the password may have leaked: the next deploy with the overlay would otherwise re-enable login with the old password. This differs deliberately from `sapphire_publication_health`, whose login persists across deploys.

**Rollback.** Removing the operator login: deploy without the overlay. Removing the role: an owner step, run
**before** switching to an older image (an older `init` does not know the role and will not touch it):
terminate its sessions, then `DROP OWNED BY sapphire_operator; DROP ROLE sapphire_operator;`. The guard
triggers stay unless migration `0067` is downgraded; that downgrade revokes the operator's DML **first**
(guarded by a `pg_roles` existence check, so it also runs where the role was never created) and then drops
the triggers and functions. A bootstrap that finds the guard missing or disabled grants the operator nothing
and revokes what it holds. The tenant-lock change (`lock_tenant` = advisory lock for every caller) is not
undone by removing the role; mixed-version deployments must know an older image still using `FOR UPDATE` does
not exclude a newer one.

### Correction writer login (Stage 2 M2-write; sign-in plan R5)

`sapphire_correction_writer` is the LOGIN role behind the level-correction write routes. It is **off by default**: `init`
creates it `NOLOGIN` with no password on every deploy, ends its open sessions, and re-converges its grants. A host enables
it with the opt-in overlay, after sign-in activation:

```
openssl rand -base64 33 > ./secrets/sapphire_correction_writer_db_password   # chmod 600
docker compose -f docker-compose.yml [-f <host overlay>] -f docker-compose.correction-writer.yml up -d
```

The overlay declares the secret and mounts it into `init` (sets LOGIN and the password) and `api` (opens a small writer
pool, 5 s statement and 2 s lock timeouts). Without the overlay there is no pool and the write routes answer 404.
**Disable:** redeploy without the overlay (NOLOGIN again, password cleared, sessions ended). Immediate stop when `init`
cannot run: `ALTER ROLE sapphire_correction_writer NOLOGIN PASSWORD NULL;` then
`SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'sapphire_correction_writer';`. The grants are
listed in `docs/standards/security.md`; they are issued only while every guard trigger (including the operator-or-writer
predicate on the two `level_corrections` row guards) is intact.

### Rollback

The roles/grants are additive and safe to leave in place — rolling back to a pre-Slice-D image
(§ Rollback above: restore from backup + redeploy the previous tag) does not require dropping
`sapphire_api`/`sapphire_worker`; the previous image's `entrypoint.sh` simply falls back to the
pre-Slice-D default secret path (`DB_PASSWORD_SECRET` unset → `/run/secrets/db_password`) and
connects as the owner again, same as before this slice.

## Nightly database dump (`backup-database`)

`backup_database_flow` runs `pg_dump --format=custom` once a night (cron `0 2 * * *`,
`SCHEDULE_BACKUP_DATABASE`) into the `backups` volume. **The nightly dump is a slim dump**:
it contains no weather forecasts and no forecast-evidence data. The evidence and
publication-proof dump is the separate `backup-<UUID>.dump` (§ Protected forecast-evidence
backup below). Defaults and settings:

| Setting | Default | How to change |
|---|---|---|
| Copies kept at rest | **1** | `[backup] keep_count` in `config.toml` or the host overlay (integer >= 1) |
| Peak copies on disk | `keep_count` for `keep_count` >= 2; **2** for `keep_count` = 1 | follows from the pre-prune (`keep_count - 1`, never below 1) plus the new dump being written |
| Table data left out | the six tables below (schema is still dumped and validated) | `[backup] exclude_table_data` (list of plain table names); `[]` = dump everything |

**Where it is configured (one place).** Per deployment, in the `[backup]` section of the deployment
config: `config.toml` plus the host's `SAPPHIRE_CONFIG_OVERLAY` file (an overlay list replaces the base
list). Code defaults apply when a key is absent. Validation (`config/backup.py`)
runs whenever any service loads the config, so a bad host config fails at deploy time, not at 02:00.
Precedence in the flow: an explicit `backup-database` flow parameter (`keep_count`,
`exclude_table_data`; for a manual one-off run) over the config over the code default. There are no
`BACKUP_KEEP_COUNT` / `BACKUP_EXCLUDE_TABLE_DATA` environment variables any more.

```toml
# config/overlays/<host>.toml
[backup]
keep_count = 1
exclude_table_data = []     # this host keeps weather_forecasts and the evidence data in the nightly dump
```

**How the backup worker gets the config.** `prefect-worker-backup` already mounts `./config.toml`
read-only at `/app/config.toml` and sets `SAPPHIRE_CONFIG`. A host with an overlay must also set
`SAPPHIRE_CONFIG_OVERLAY` and mount the overlay file on that service, exactly as on the other config
readers (done in `docker-compose.macmini.yml`, `docker-compose.nepal-cloud.yml` and
`docker-compose.staging.yml`). The worker reads only the `[backup]` section (`load_backup_config`);
it needs no database access for this and gets no new privilege. If `SAPPHIRE_CONFIG` is unset or the
file is unreadable or invalid, the run fails before anything is pruned or written: it never silently
falls back to the slim default on a host that meant to keep the data.

Default excluded data, closed under foreign-key reference (`db/metadata.py`): `weather_forecasts`,
`forecast_evidence_blobs`, `forecast_evidence` (FK to the blobs), `forecast_preservation_attestations`
and `forecast_weather_summaries` (FK to `forecast_evidence`), `protected_backup_forecast_proofs`
(FK to the attestations). The closure is required: with only the blobs excluded,
`pg_restore --single-transaction --exit-on-error` (`scripts/restore-rehearsal.sh` and the manual restore
procedure) aborts at the `forecast_evidence` foreign keys. Config load (and the flow, for an explicit
parameter) refuses an `exclude_table_data` that is not closed, names a table that does not exist, or
contains anything but a plain identifier, and a unit test recomputes the closure from the metadata. Tables are passed to `pg_dump` schema-qualified
(`--exclude-table-data=public.<table>`). The evidence tables' append-only triggers do not fire on a
restore (they guard UPDATE, DELETE and TRUNCATE, and triggers are created after the data load), so the
slim dump restores cleanly.

Retention order: sweep stale temps, prune to `max(keep_count - 1, 1)` (never zero copies
during a risky dump), headroom check, dump to a temp file, validate (`pg_restore --list` must show
`TABLE DATA public access_tokens` and a `TABLE` entry for every excluded table), publish atomically, and only
then prune to `keep_count`. A failed, timed-out or invalid new dump never reaches that last prune, so the
previous copy survives. The optional Keycloak dump follows the same retention. The completion log line
`backup.completed` lists `excluded_table_data`, `keep_count` and `retained_count`.

**Headroom.** The newest existing dump must be x `HEADROOM_MULTIPLIER` (2) free, else the run fails
loudly before dumping. **Deploy step when switching to slim dumps:** delete the old full dumps by hand
once, so the first slim dump fits (the old full dump is judged as the "newest dump": 212 GB needs 424 GB
free). Confirm a current protected backup first.

**Stored deployment parameters.** `register_deployments` (run by `init` on every deploy) copies the
stored `backup-database` parameters so operator values such as `backup_dir` survive, but it **drops
`keep_count` and `exclude_table_data`** (logging `deployment.backup_parameter_dropped`): those belong to
the `[backup]` section, and a stored copy would silently override it on every scheduled run. A host
that stored `keep_count=2` before this change (the mini) is therefore cleaned by its next deploy; no
manual step is needed.

**The default is fleet-wide.** Any host whose nightly dump must keep `weather_forecasts` or evidence data
(for example a host with no other copy of old NWP forecasts) sets `exclude_table_data = []` (or a
shorter, still FK-closed list) in its overlay `[backup]` section and makes sure the backup worker mounts
that overlay (see above). The Mac mini overlay states its choice explicitly (keep 1, default six
tables). The Nepal overlay carries a commented example only; the owner decides there. A host that
publishes forecasts should weigh this: the nightly dump is then the only restorable copy of old NWP
forecasts, while evidence and publication proof are covered by the protected backup either way.

**What the nightly dump is not.** It is not the evidence backup for a publication host. The publication gate
reads only the separate protected backup (`backup-<UUID>.dump`, written by `ops/evidence_backup_host.py`, a
full dump with its own restore proof). The nightly `sapphire_*.dump` is only checked by the watchdog for
freshness (newest file with size > 0). `scripts/restore-rehearsal.sh` detects a slim dump (no
`TABLE DATA public forecast_evidence_blobs` entry), prints a note that the evidence chain is not checked,
and fails loudly if evidence verification was requested for it; full dumps are verified exactly as before.

On the Mac mini staging host there is no separate backup volume: the backups folder is a plain
directory on the internal disk, so every retained dump counts against the same disk the
database lives on.

## Protected forecast-evidence backup (Plan 340 T2)

The existing `backup-database` Prefect flow (see § Nightly database dump below) remains the
short-term operational backup. By default it is a slim dump with no forecast-evidence data, so it
never counts as evidence preservation and no publication gate reads it. For
CHWRR publication, run the host-side `uv run python -m sapphire_flow.ops.evidence_backup_host`
on a daily host schedule with `backup --target <protected-directory>
--database-volume <host-postgres-volume-path>` from the deployed checkout. The target
and active PostgreSQL volume paths must already exist on different filesystem devices.
Use a separately mounted, access-controlled, encrypted target; the code checks device
separation, hashes and restore, while encryption and volume capacity require operator
verification. `--compose-file`, `--config` and `--rehearsal-script` can override their
checkout defaults. Backups use a host lock, a full custom-format `pg_dump`, immutable
Docker image IDs, and a disposable database restore. Each successful bundle has a
`backup-<UUID>.dump` and matching `.json` manifest, plus content-verified image archives
in `images/`. The restore checks a representative forecast and every pending
published ID in the exported database snapshot: hashed output values, snapshot
and artifact bytes, and runtime image identity. Docker loads each pinned image
archive and checks its image ID. The host appends an attestation for the sample
and each pending publication only after these checks. A manifest stays
`backup-<UUID>.pending.json` until every attestation is reconciled; only the
final `.json` is visible to health. The pending manifest itself is written to
a temporary file and atomically renamed, so an interrupted write cannot become
a discoverable pending manifest. A publication after the snapshot cutoff
remains pending for the next run, including a later publication of the same
forecast ID. `reconcile` can finish an interrupted pending
manifest without repeating the dump.
An explicit reconciliation failure projects invalid health and pending IDs
through the restricted host role, just as a failed scheduled backup does.

Before starting a forecast worker, build its final image, obtain its immutable image ID
with `docker image inspect`, set that value in `SAPPHIRE_IMAGE_DIGEST`, and recreate the
worker so its environment matches the running image. An empty or mismatched value yields
`evidence_incomplete` and stops the protected backup. Retain each referenced image archive
and every protected dump and manifest until Plan 344 supplies a tested archival and
supersession procedure. The T2 implementation does not prune protected bundles.
Forecast evidence, linked outputs and artifact metadata are likewise protected by
database guards; `evidence_retention_days` has a 2,192-day floor and does not authorize
deletion at that age.

Run the same command with `health` after each scheduled backup and monitor its exit code
and JSON `status` (`verified`, `missing`, `stale`, `invalid`). It verifies the latest
manifest, dump and image hashes, the distinct device, and the configured
`protected_backup_max_age_hours` (36 by default). A failed run or unhealthy result must
alert operations. The restricted projection also reports pending and overdue counts, oldest
pending time, failed forecast IDs, last backup attempt and retry due time.
The retry due time advances only after an actual backup or reconciliation
attempt; if it is in the past, the retry is overdue. Configure
`publication_proof_window_hours` (36 by default) and
`publication_proof_retry_hours` (24 by default) for CHWRR. An overdue proof
blocks new publish writes and makes the host health command exit nonzero even
when the representative backup is otherwise healthy. Plans 341/342 must call the fail-closed publication gate before
enabling a CHWRR publish path; T2 ships the gate but no publication API. This is separate
from the existing generic backup watchdog.
Plan 341 T3 must pass `publication_proof_window_hours` into the API's
`PgForecastPublicationStore`; until that route exists, the store's default is
36 hours.
Use `assess --forecast-id <UUID>` with the same target and database-volume arguments
to read a forecast's immutable capture status, derived effective preservation status,
attestation ID and remaining reasons. This is a host operator read path; Plan 341
will decide how to surface it through the authenticated forecast API. Assessment
checks retained attestations newest first and uses the newest verifiable proof;
a damaged newer bundle does not invalidate an older intact one.

A protected dump is taken before its own attestation is appended. After disaster
recovery from that dump, follow this host procedure before starting forecast
workers or consumer routes:

1. Provision a fresh, empty PostgreSQL volume and determine its existing host
   mount path before running the verifier; `verify_separate_target` requires
   both paths to exist. Mount the access-controlled protected target on a
   different filesystem device. Select the newest completed
   `backup-<UUID>.json` and matching `.dump` from that target and record its
   backup ID and timestamp. Run `health` to determine whether the newest
   bundle also meets the live freshness limit. Independently verify the
   selected bundle's hashes and image archives without that age limit before
   restoring it; a stale bundle may be a valid recovery source while CHWRR
   publication remains closed until a fresh backup succeeds. If the selected
   bundle is invalid, investigate or select an older retained bundle and
   verify that one. Never restore an unverified dump. This one-time host check
   uses the same verifier as `health` (substitute the actual paths and ID):

   ```bash
   uv run python <<'PY'
   from datetime import UTC, datetime
   from pathlib import Path
   from sapphire_flow.ops.protected_evidence_backup import verify_protected_backup

   target = Path("/protected/path")
   volume = Path("/host/postgres/volume")
   backup_id = "UUID"
   result = verify_protected_backup(
       target / f"backup-{backup_id}.json",
       target=target,
       database_volume=volume,
       now=datetime.now(UTC),
       max_age_hours=None,
   )
   if result.status.value != "verified":
       raise SystemExit(f"Protected bundle invalid: {result.reason}")
   print(f"Verified protected bundle {backup_id}")
   PY
   ```
2. Restore the deployment secrets, including `db_password` and the scoped
   API, worker and backup-role secrets, before starting any Compose service.
   Load each image archive listed in the selected manifest from
   `images/<image-digest-without-sha256-prefix>.tar` with `docker load -i`,
   then confirm its immutable ID with `docker image inspect`. Use a compatible
   deployed checkout/image for the restored schema. Keep the API and workers
   stopped while restoring.
3. Start only PostgreSQL on a fresh replacement volume. For the default
   `sapphire` database/user, restore the selected custom-format dump from the
   host into that fresh database:

   ```bash
   docker compose up -d --wait postgres
   docker compose exec -T postgres pg_restore --single-transaction --exit-on-error --clean --if-exists --no-owner --no-acl -U sapphire -d sapphire < /protected/path/backup-UUID.dump
   ```

   Replace `/protected/path/backup-UUID.dump` with the verified dump and adjust
   the database user if deployment configuration differs. Confirm PostgreSQL
   has completed first initialization and is healthy before `pg_restore`;
   do not run this command against a live production volume.
   A dump taken at schema 0110-0112 and restored with `--no-acl` leaves the
   default PUBLIC EXECUTE on the level-correction functions, which migration
   0113 refuses (and `init` runs migrations before the role bootstrap). Before
   `init`, as the database owner, run
   `REVOKE ALL ON FUNCTION public.level_correction_validate(jsonb,text,uuid,timestamptz,jsonb,uuid) FROM PUBLIC;`
   and, if the `sapphire_worker` role already exists, `GRANT EXECUTE ON FUNCTION
   public.level_correction_validate(jsonb,text,uuid,timestamptz,jsonb,uuid) TO
   sapphire_worker;` (0113 also refuses a worker without EXECUTE). Only the
   validator needs this before 0113; revoking `level_correction_apply(float8,jsonb,timestamptz)`
   from PUBLIC as well is harmless and redundant (0114 converges it). The remaining
   grants come back with the bootstrap; a dump at 0113 or later needs nothing.
   The real dump-copy rehearsal (a dump at 0106) passed on 2026-12-17: sign-in runbook section 7c.
   Downgrading below 0114 or 0113 is a separate, evidence-checked step:
   downgrade 0114 first. After a downgrade to 0113 with live corrections above
   1 m still present, new captures can store evidence that the 1 m clamp
   cut; a later re-upgrade to 0114 then refuses until that evidence is
   reviewed. Start
   `prefect-server`, then run `docker compose run --rm init` to apply compatible
   migrations and bootstrap scoped roles. Stop `prefect-server` again before
   bringing up maintenance workers; no scheduled forecast work should run
   during recovery verification.
4. The host `reconcile` and `assess` commands use `docker compose exec` in
   `prefect-worker` and `prefect-worker-backup`. Start those two containers
   without their Prefect polling commands, using a temporary Compose override
   in the same project directory:

   ```yaml
   services:
     prefect-worker:
       command: ["sleep", "infinity"]
     prefect-worker-backup:
       command: ["sleep", "infinity"]
   ```

   Run `docker compose -f docker-compose.yml -f maintenance-override.yml up -d --no-deps prefect-worker prefect-worker-backup`. The override contains
   no secrets; use a local file under operator control and remove it after
   recovery. `--no-deps` keeps Prefect scheduling stopped. From the same
   Compose project, run the host `reconcile --backup-id <UUID>` with the same
   target, database-volume and Compose arguments. It rechecks the manifest,
   bytes, disposable restore and pinned image load, then verifies the live database's snapshot,
   artifact and output-value digests before re-appending the attestation that
   was created after the dump. Repeating it is safe when the existing proof
   matches; a conflicting proof fails. Run `assess --forecast-id` for the
   manifest's sample forecast and `health` for live freshness. Stop the two
   maintenance containers, remove the override, and start normal services
   only after their operational checks pass. Keep CHWRR publication disabled
   until a new protected backup passes if the retained bundle is older than
   the configured freshness limit.

The weekly `scripts/launchd/prune-docker.sh` now asks the backup worker whether any
forecast evidence exists. Once evidence exists, it skips image pruning entirely,
including dangling images; an unreadable inventory also skips and reports failure.
Build-cache pruning continues. This preserves image bytes on the Mac mini even though
its protected backup cannot run, at the cost of image-disk growth until Plan 344.

Capacity sign-off must use a measured full dump and six-station daily growth. The
`estimate_six_year_bytes` helper counts live evidence, every unpruned daily full dump
over the interim period, and pinned images; this is deliberately a conservative estimate
until Plan 344 replaces the interim retention strategy. Record the protected target path,
encryption, free capacity, backup duration, restore duration and monitored schedule in
the deployment record before publication activation. The Mac mini test host has no
separate protected volume, so its CHWRR publication gate stays closed. The DHM server's
separate target path and capacity remain deployment inputs.
The T1 synthetic six-station capture measured 302,653 bytes per cycle. At four cycles
per day, a 1 GiB starting dump and 2,192 unpruned daily full dumps imply roughly
5.27 TB before image archives and other database growth. This is an illustrative
lower-bound scenario, not a Nepal capacity measurement. The clean-volume test restore
uses a tiny seeded database and took about 15 seconds locally; a Nepal-sized restore
duration remains to be measured on the DHM target.

**CHWRR activation check.** Before enabling the later publication routes,
record the separate encrypted target and its access controls, confirm the
worker's image ID matches `SAPPHIRE_IMAGE_DIGEST`, run a protected backup and
clean restore, check `health` is `verified` within the configured freshness
window, and inspect `assess --forecast-id` for representative first-run
forecasts. Capture-time `evidence_incomplete` remains visible even if an
image-byte-only gap is later covered by an attestation. A complete assessment
does not prove deterministic model replay or outcome verification. Plan 341 T2b
checks and attests every pending published forecast in the restored dump, with
an overdue deadline alert and a gate on further publish writes. Before
activation, measure a six-station run and restore on the DHM target, and confirm
that the daily interval clears the expected backlog. An individual forecast may still be published
while its proof is pending when the protected backup system is healthy.
Neither Plan 340 nor the Mac mini test host enables CHWRR consumer publication.

## Forecast raw-lineage ACL upgrade

Revision `0071` and role bootstrap grant API/worker SELECT only on an explicit safe
column list for `forecasts` and `rejected_forecasts`. Both `input_lineage` columns,
whole-row SELECT and whole-row JSON reads are unavailable to these roles. Deploy the
matching STANDARD store projections with the ACL upgrade. Do not restore blanket
SELECT to repair an old image. The existing backup principal retains full dump access.

Bootstrap revokes stale PUBLIC/runtime table and lineage-column grants before later
preflights and before applying safe grants. Unknown inherited/SET ROLE or indirect
owner-object authority refuses; have the owner review it, never auto-grant around it.
A failed migration rolls back atomically, unlike bootstrap's committed early revokes.
Bootstrap ignores actual session-local temporary functions/views in all object preflights
and applies existing managed health-role restrictions before lineage checks. Ownership
refusal, LOGIN/credentials and later narrow grants remain unchanged. Init runs migration
**before** bootstrap: unsafe inherited migration authority still refuses atomically. An
authorized operator must resolve managed-role drift through approved role maintenance
before retry; bootstrap ordering does not promise init can repair every starting state.
Downgrade keeps the restrictive ACLs and does not remove retained evidence. TEST INSERT
and COPY refusal in `0069`/`0070` is unchanged. This partial boundary does not close the
remaining ordinary-reader or activation holds. Separate
[mixed restore canaries](security.md#mixed-backup-restore-canaries) cover local synthetic
snapshot preservation and narrow publication-health composition only, not deployed
role rollout, password-validation, off-box recovery, image archival or retention proof.

## Dormant forecast publication and rejection isolation

Migration `0070` adds publication/status guards and STANDARD-default rejection columns.
It does not enable TEST data: `0069` remains unchanged and TEST rejection INSERT/COPY
also unconditionally refuses. Existing STANDARD writers/readers retain their behavior.
No activation command, inventory relation or new role grant ships here. A well-formed
inventory is not verified compatibility, complete coverage or operator authority.

Before any future activation, close T1d/T3 isolation and verify immutable image IDs/digests
and source SHAs for the API, every worker, queued/running jobs, registered deployments,
operator/scheduled containers and compatible rollback release. Missing, mixed, unknown-drain
or unsupported inventory refuses. Runtime roles never self-activate; the delivery operator
has no activation authority. A separately reviewed authorized capability is still required.
Keep the gate off during upgrades. The provisional-input permission is not output readiness.

`0070` downgrade refuses retained TEST forecasts or TEST rejections. An INSERT refusal
alone does not make an older publication reader safe for already-retained TEST rows.
Do not roll application images back on a mixed database without verified compatible
isolation; use an authorized isolated restore instead, never delete provenance to unblock.
Both raw lineage columns and rejection SQL source/tenant linkage remain preactivation holds.

## Dormant provisional-discharge migration

Revision `0068` creates separate protected measurement/feed/reference/conversion
relations. It seeds no permission or provisional values. Normal workers and the API
remain unwired and cannot read or write protected content. Keep this path disabled:
the full reader inventory, compatible rollback inventory, proof-recording authority
and activation command are not implemented. The existing delivery operator remains
delivery-only; do not borrow its credential or the migration owner credential for
conversion jobs. No deployment or live grant is authorized by these schema changes.

Downgrade refuses if **any** protected relation has rows, including reference proofs
or a permission record. It never deletes evidence to permit rollback. Empty-schema
roundtrip tests use disposable PostGIS16. Protected data belongs to the existing
restricted backup/retention boundary. Future activation still needs the full reviewed
inventory and rollback policy; a successful migration or fixture conversion proves
neither activation readiness nor forecast delivery.

Runtime bootstrap grants SELECT only to ordinary public table/view relations;
protected provisional relations never receive transient blanket grants. Protected
stale table/column ACLs are removed during runtime convergence, before later backup
preflights. A deliberate backup-ownership abort is tested with real API/worker
sessions and a committed protected canary. The existing operator safe-state block
remains first. A failed bootstrap still fails deployment; denied protected access
is not permission to continue starting services after that failure.

A gate's only permitted state change is table-owner-session enabled→disabled with
all metadata unchanged. It is a fail-closed stop, not activation authority: no runtime
write grant, enable command, re-enable update or permission deletion is added.
Disable and append serialize through a tenant transaction advisory lock. Owner SQL
errors can include protected bound values; do not publish raw database diagnostics.
Protected FK dependencies block delivery deletion/replacement and must not be
removed by cascading deletes. Full future activation/audit/rollback work remains held.

Protected writes require READ COMMITTED transactions. Fixed-snapshot levels are
refused by both the append store and SQL guards; do not retry under owner credentials
or change isolation to bypass another safety hold. Future nonowner writer setup must
review the source-table privileges required by TABLE SHARE/FOR SHARE separately.
No additional grant or live execution path is provided by this migration.


Revision `0069` also protects the forecast input-station lineage join. Role bootstrap
keeps `forecast_input_stations` in the existing early table/column ACL revocation and
catalog SELECT exclusion sets, after operator safe-state and before backup preflight.
Rebootstrap must preserve denial even with stale PUBLIC column grants and a failed
later preflight. Backup-role SELECT remains unchanged. The generic database browser
excludes the join from inventory, detail and rows. No TEST writer or runtime grant is
enabled by this migration; normal owner SQL/COPY still hits the deployed refusal.


## A1 private verification implementation (not operationally qualified)

`.github/workflows/private-verification.yml` adds the existing controlled same-repo
PR bootstrap and installed-main push route. It is not dispatch-only. Legacy
`ci.yml` remains unchanged: **do not publish a PR/event until T2 contains its private
consumers and unsafe outputs**. This local implementation does not install provider
controls, credentials or the report receiver and does not authorise private execution.

One `verify` job declares environment `private-verification`. All credential
references occur in its captured execution step. This is deliberate within-job
consolidation: local coverage files and private reports never require a public
cross-job artifact bridge or an unprovided private download service. The original
check contexts are not replaced by this patch; required-check mapping remains A2
work after owner merge and installed-main proof. Runner capacity/runtime on this
cold consolidated path is an unproven T2 condition, not a performance claim.
Image contexts are archived from the bound Git commit into fresh private scratch,
not copied from a workspace that tests may have populated with untracked files.
Extraction and project tests use checkout-equivalent umask 022 (regular files 0644,
executables 0755). The enclosing work and evidence directories remain 0700; report
and key handling retain their private permissions.
Both image probes/scans consume the captured immutable IDs; no image is exported.
After a successful image build, scan/report enforcement and SBOM generation/validation
record separate private outcomes. Trivy findings, operational errors and malformed
reports do not suppress the SBOM or applicable identity/import proof. Default proof
requires a valid SBOM, not a green scan; Aquacast proof retains its independence from
SBOM. Any required component failure keeps the aggregate image gate failed, even if
later independent checks pass.
Private `disk-snapshots.jsonl` records total/used/free bytes, device and path labels
before the gate loop, after every result (including blocked/aggregate gates), and
after builder cleanup: 15 ordered samples. Root, workspace, attempt work and default
Docker-root paths are labelled; matching device IDs identify shared filesystems.
Unavailable observations are explicit nulls, never zero capacity. These boundary
snapshots are sampled evidence, not peak-use measurements, and do not discover a
nondefault Docker data root. They travel only in the existing private report; a job
killed before delivery supplies no report or snapshots.

| Existing substantive CI job | Retained private gate/evidence |
|---|---|
| `lint` | Plain frozen sync; PR release-target and map-contract checks; ruff check/format; ShellCheck; pyright JSON plus ratchet; Trivy filesystem HIGH/CRITICAL fixed-vulnerability gate. |
| `unit` | All four existing `tools/unit_shards.py` partitions, `-n auto`, Aquacast extra and exact shim-node pass proof; scripts-shard sequential ordering regression; sysmon configuration/core proof; coverage and JUnit. No degraded private coverage. |
| `unit-coverage` | Require all four successful shards and nonempty files; combine with `--keep`; whole-suite report, still informational/no new threshold. |
| `wheel-only-guard` | Separate environment; no-build/no-cache guard before the existing ForecastInterface/recap exception reinstall. No new exception. |
| `integration-shard` | Gate names `integration-heavy` and `integration-<leg>` for each id in `CATCH_ALL_SHARD_IDS`, native partition proof, unchanged live/slow exclusions and a fresh pinned PostGIS container per shard. `integration-heavy` runs the selectable performance group first in its own pytest process and JUnit, then heavy; the `rest*` legs run their groups only. |
| `integration` | Explicit fail-closed dependency assertion over all three integration results; a failed/missing shard blocks the aggregate. |
| `build-image-and-scan` | Actual default amd64 build/load, curated operator-script smoke, Trivy JSON/envelope/table gate and private SARIF, Syft/valid CycloneDX, existing immutable-image identity/resource/optional-dependency probes and entrypoint/venv isolation; mandatory twice-clean deployment smoke with sentinel and separately retained component outcome. |
| `aquacast-release-image-proof` | Actual Aquacast amd64 build/load and existing identity/shim/import/entrypoint/isolation proof, without missing-token degradation. Also applies the same private scan/SBOM gates to this variant. |

`tools/private_verification.py::CI_JOB_GATES` and focused tests bind this mapping to
the actual eight legacy jobs and their shard sets. The shell runner retains the
commands; the Python runner owns completeness, admission, private capture and
receiver delivery. Independent gates continue after a failure; dependencies are
explicitly blocked, never passed by skip. Each command group has a timeout, and the
job has a 180-minute hard ceiling. That ceiling does not guarantee report delivery
on hard kill, disk exhaustion or cancellation; these are failures, never successes.
Retries are not gate exemptions: image scan operational errors get a second attempt;
the vulnerability verdict is evaluated once from the resulting JSON. Tool download
failures fail preparation rather than silently accepting an arbitrary installed tool.

Pinned existing Actions prepare public tools before private fetches. Trivy's action
scans only a newly created empty bootstrap directory to install its tool; it is NOT
the substantive filesystem gate. Actual scans run under private capture. UV/Trivy
caching and Buildx binary caching are disabled, and no upload-artifact, SARIF upload,
build record, build summary or cache export is configured. Buildx public post-job
cleanup is disabled; cleanup runs privately. Fresh per-attempt temporary caches
allow within-job reuse only. No shared cross-run cache is restored or trusted.

### Admission and private report contract

The environment-scoped `PRIVATE_VERIFICATION_ADMISSION` is an exact JSON object
matching the `Binding` fields: repository, event, ref, source SHA/tree, base/head
SHAs, workflow ref/SHA, run ID/attempt, actor/triggering actor, job and environment.
For main pushes the base is empty and head equals source. For PRs, both repositories
must be canonical, base branch main and checkout parents exactly event base/head.
Both actors must be the same human. Duplicate/extra/missing fields or mismatch fail.
The owner-reviewed admission record must cover this exact final candidate/attempt;
records cannot be reused for changed source or retries. The code checks before gate
commands, between gates and before/after delivery. Git tracked-source drift fails.
Provider snapshots/records do not prove that the current remote ref has not changed:
provider ref/reviewer controls and final owner freshness verification remain required.

The record and YAML conditions are result binding, **not credential authority**.
T2 must qualify actual environment review/ref semantics, effective secret scope,
remaining admission cases against this verifier, and contain legacy/dynamic consumers
before bootstrap. It must not treat prior marker or local capture tests as that proof.
The report-only SSH key is not a deployment/image-delivery/runtime/publication key.
Gate subprocess environments omit the report key and Actions runtime cache tokens;
this is exposure reduction, not process isolation from the trusted reviewed code.

Environment-scoped inputs for the captured step are `RECAP_DG_CLIENT_TOKEN`,
`AQUACAST_TOKEN`, `PRIVATE_VERIFICATION_ADMISSION`, `PRIVATE_REPORT_SSH_KEY`,
`PRIVATE_REPORT_KNOWN_HOSTS` and `PRIVATE_REPORT_TARGET` (`user@host`, port 22).
No values are provided by this patch. Both source credentials are mandatory; no
Dependabot/fork/degraded route is introduced. Existing key custody/scope/migration
and the provider-control prerequisites remain T2 work, not a reason for rotation.

Private command stdout/stderr, workflow-command files, coverage/JUnit, dependency
failures, scan/SBOM diagnostics and image identities stay under a fresh mode-0700
attempt directory outside the checkout. Known credential byte strings are removed
from packaged evidence; this is not a guarantee against malicious transformed-secret
exfiltration. The reviewed source/host remain trusted. The report is a gzip tar
containing the exact binding, complete gate outcomes, source-file hashes and private
evidence. Nonregular evidence, excessive file count or size fails; there is no
silent truncation/public fallback. Uncompressed evidence and compressed report are
each limited to 64 MiB. T2 must measure actual report sizes and receiver limits.

The sender reuses `receive_build_report.py` unchanged: eight-byte big-endian length,
opaque report bytes and EOF over forced-command SSH `upload-build-report`. It pins
host keys, disables interactive auth/agent/proxy/forwarding and requires exit zero
plus exactly `REPORT_RECEIVED` with newline. Delivery failure fails verification,
even if all gates passed; failed gates remain failed even after report receipt.
`PRIVATE_VERIFICATION_COMPLETE` means required local gates plus durable receiver
acknowledgement, **not administrator-accepted custody, merge or deployment approval**.
Receiver confinement, independently bound inbox, accessible complete private reports
and separate administrator-owned copying/acceptance remain operational requirements.
Private errors are never echoed as public failure explanations; only the fixed
complete/failed status is emitted. Local tests use synthetic commands/transports;
they do not prove actual GitHub post-job visibility, SSH or runner isolation.

T2 must execute the final real gates and both images with approved credentials,
verify public/failure/post-job paths and actual cold capacity, and preserve full
private evidence. Final full-suite validation after the last change remains required
before merge. Old receiver test/full-suite results apply only to unchanged receiver
code, not this verifier patch. No A3 export, release publication, runtime activation,
model run or backup commissioning is implemented here.


### Test subprocess environment isolation

Canonical-origin test fixtures clear inherited `GIT_CONFIG_PARAMETERS`,
`GIT_CONFIG_COUNT` and `GIT_CONFIG_KEY_*`/`GIT_CONFIG_VALUE_*` before constructing
clean or test-owned negative cases. Production destination checks still reject
rewrites; negative tests verify their own local configuration rather than relying
on ambient authentication settings.

The disposable native uv cache probe explicitly targets its own `.venv`. It excludes
parent `VIRTUAL_ENV`, `UV_PROJECT` and `UV_WORKING_DIR` selectors. A guard immediately
before both uv subprocess calls requires the target to stay inside the test directory
and differ from the running interpreter and parent environment targets. Local pure
boundary tests fake subprocesses; they do not qualify the native sync/build behavior.
The corrected native probe remains in the unchanged CI suite.

## Manual canonical release → private staging delivery

`private-verification.yml` now dispatches only the reviewed published canonical tag
through `staging-release`; it is not an automatic PR/main private verifier. Legacy
CI and its package secrets remain unchanged. The bounded owner-approved ADMIN-key
exception replaces the earlier bootstrap route without satisfying old isolation
criteria. All eight substantive gates remain, as thirteen outcomes (twelve before the third integration shard); PR-only comparisons
are explicitly mapped to canonical publisher/source/tag/state validation, not fake
PR fields or green skips.

`release_identity.build_receipt` with its release adapter produces both images once.
Independent image component failures survive receipt failure. Export uses their
captured IDs; descriptor/config validation preserves raw ID semantics. The final
SSH step follows fresh admission and cannot rebuild, publish or activate runtime.
Default success is sealed deliver-only acceptance; load needs a separate receiver
approval. Native target probes, when authorised, run without protected mounts/network.

The [runbook](../deployment/actions-staging-release.md) lists exact configuration,
private/digest-only output boundaries, capacity accounting and per-run live holds.
Fixed controller checkpoints distinguish setup, admission, local source, remote
snapshot/validation and payload boundaries without publishing private diagnostics.
Payload preparation emits no per-gate or nested-validation cadence. Checkpoint PASS
is not proof of builds, server contact or successful delivery; final status and the
existing receipt/admission contracts remain authoritative.
No local synthetic result is provider/cold-capacity/transport qualification. Old
8df full-suite evidence applies only to old bytes; the new patch needs review and
final full validation before owner publication.

Shared-tool effects also apply outside this manual route: the owner `build-receipt`
CLI now rejects any release-state change during a build instead of recording a
refreshed state; its Git contexts restore 0755/0644 Git mode parity (which can change
layer bytes from older owner builds); legacy CI identity probes now use `--pull never
--network none`. Existing publisher/probe and backup compatibility tests remain in
the final suite. The 40-minute transfer step accounts for pre-SSH work, cleanup
and strictly nested receiver/sender budgets; the 180-minute job is not extended.
The internal phase is 2340s plus an external 60s cleanup margin. Its sender
reservation remains 60s, with SSH bounded to 1261–1500s and the receiver to 1200s.
At 441s preparation the full 1500s sender allowance leaves 339s internal slack;
1019s preparation admits 1261s, while 1020s refuses SSH. The original deadline
still includes preflight and wire creation. The maximum secret-in-step exposure
window grows from 30 to 40 minutes; credential scope and cleanup do not change.
Operators must assess whole-job headroom before dispatch: the observed failed
run had about 66 minutes left at transfer entry, but the 180-minute cap still
supersedes the step. No delivery guarantee or automatic retry follows from this
extension. See the staging release runbook for retained-byte recovery limits.

The staging controller requires exactly eight successful preparation outcomes:
`checkout`, `uv`, `buildx`, `trivy`, `syft`, `route`, `engine`, `exporter-smoke`.
Missing, extra, skipped, failed or cancelled preparation cannot admit image gates.
This does not change the historical private verifier or legacy `ci.yml` mapping.
The existing dispatch field adds a public-only `exporter-smoke-only` choice; all
private/SSH steps also require strict-route success and a positive deliver/load
allowlist. A successful smoke-only environment record is not a release receipt.

Public route/source validation has a 15-minute bound; hosted daemon setup has
three minutes and exporter smoke five. No new verification/transfer-preflight
cap or whole-job budget increase is added. The 180-minute job and substantive
gate deadlines remain; only the transfer step grows from 30 to 40 minutes,
without a worst-case delivery guarantee.
The first hosted qualification remains an operational hold until the exact
Docker 28.0.4/containerd + docker-container builder smoke passes; scanner/runtime
compatibility still needs the separate complete private attempt.

Pre-route failures, including setup-uv failure, intentionally cannot reach private
diagnostics because strict route success is mandatory. This differs from a
post-route preparation failure, which can still produce the existing approved
diagnostic. The shared smoke checks are not a receiver/envelope/load rehearsal.

### Swiss overview performance and Aquacast runner capacity

The required production benchmark node is
`tests/integration/store/test_swiss_overview_performance.py::TestSwissOverviewPerformance::test_134_station_bounded_reads`.
The sustained stress node is
`tests/integration/store/test_swiss_overview.py::TestSwissOverviewIsolated::test_134_station_bounded_reads`.
Do not merge these into one pytest process. Public CI and private verification both run
performance first inside the existing heavy leg/gate; matrix IDs, private gate names (heavy, mid, rest) and
the success-only `integration` aggregate stay unchanged.

The production budget is p95 strictly below **1.25 seconds** for 134 stations × 10
steps × 7 quantiles. Raw payload remains at most **393216 bytes** and query count
remains stable and at most **12 per request**. This owner-approved CI latency budget
change does not alter runtime/scientific behavior or qualify live performance.

The performance step writes one allowlisted numeric JSON record before its budget
assertions. Public CI uploads only that file on a non-cancelled performance failure;
upload failure cannot make the failed test green. Budget errors also include measured
query counts, raw bytes or p95 and their limits in the log, so an upload failure does not
lose those measurements. No response body is written or uploaded. Private verification
retains the same bounded JSON and its separate JUnit file in its existing evidence bundle,
without changing gate names or transfer fields.

The Aquacast image-proof job remains a literal `ubuntu-latest` job with a 35-minute
timeout. After checkout identity and before buildx, a two-minute token-present-only step
requires at least 20,000,000,000 free bytes on `/`. This is a minimum operational
precondition, not proof that the image fits. A valid reading at or above the minimum is a
strict no-op: the step does not inspect or remove either SDK root. Below the minimum, it
validates both roots and the mount table before removing either root, and may remove only
`/usr/local/lib/android/sdk` and `/usr/share/dotnet`. The capacity parser preserves and
rejects trailing records and rejects decimal values outside Bash's supported signed range
before comparisons. It never runs on local, staging or production hosts. A complete
Aquacast build, Trivy gate and release-identity/import proof is still required.

### Forecast-scoped NHS provider configuration

The optional `docker-compose.nhs-forecast.yml` adds a shared read-only provider file
for the default worker and a forecast-only registration input on init. It does not
change the base worker overlay chain. Follow the maintained [NHS configuration
procedure](../deployment/nhs-forecast-configuration.md), including full Compose-file
invocation inventory, two-stage activation, effective hashes and clearing the owned
deployment key before image rollback or mount removal. Operational provider files
are not committed. This wiring grants no deployment or provider-polling authority.


### Selected operational-weather migration prerequisite

Before enabling the default-off `recap_combined` selector, verify migrations
0081/0082 are applied and the normal post-migration role bootstrap has completed.
They supply the
operational binding role, dedicated cache, immutable parent marker and explicit
runtime grants. Verify the intended worker/API roles, not only an owner connection.
Downgrades refuse retained operational bindings/cache or selected forecast evidence;
this is not permission to delete them. Existing NULL/1 forecast markers cannot be
reinterpreted by switching the route on an identical retry.

The invocation still requires explicit UTC-midnight issue/claim equality. Schema
readiness does not prove live provider identity, real-model readiness or scientific
acceptance. Deployment and activation need their existing authority; this note
grants none. See [configured operational daily weather](../spec/types-and-protocols.md#configured-operational-daily-weather)
and the [storage privilege boundary](security.md#selected-operational-weather-storage-boundary).


### Weather evidence version 2 (time MVP M2a3)

Migration 0086 widens the selected cache/forecast version constraints and adds
nullable JSONB attempt context to the existing cache table. Existing v1 rows keep
NULL context and unchanged payloads/hashes. It grants no privileges and changes
no primary key. Downgrade refuses while any v2 cache or forecast parent remains;
never delete retained evidence to force a downgrade. Normal preparation still
writes v1. This migration is a prerequisite for later qualified-grid activation,
not authorization to switch Nepal models or deploy this branch.

### Unknown training provenance migration (0088)

Deploy matching readers with migration 0088 before importing an unknown artifact.
Existing records retain known provenance; no training date is fabricated. A clean
database can downgrade; downgrade refuses while unknown artifacts exist. Do not
delete forecast evidence or fill invented dates to roll back. Use a forward fix
once unknown artifacts have been admitted. This change does not publish or
activate a model assignment.
