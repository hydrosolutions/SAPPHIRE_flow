# Mac-mini Staging Deployment

Operator runbook for running SAPPHIRE Flow v0 on a dedicated Apple
Silicon Mac mini. Target audience: the IT specialist doing the
install, plus any hydrologist or ML expert who needs to reach the
staging API from a team laptop.

Paired plan: `docs/plans/046-mac-mini-staging-deployment.md`
(Stream C + D).

## TL;DR

```bash
cd ~ && git clone https://github.com/hydrosolutions/SAPPHIRE_flow.git
cd SAPPHIRE_flow
# Provision the two read-scoped token files first (see Build-time secrets below).
export RECAP_DG_CLIENT_TOKEN=$(cat secrets/recap_dg_client_token)
export AQUACAST_TOKEN=$(cat secrets/aquacast_token)
./scripts/bootstrap-mac-mini.sh
```

Supply the [build-time secrets](#build-time-secrets) before running bootstrap;
it does not provision private-repository credentials. The bootstrap script
also cannot perform the three things
macOS / the hardware won't let a script do:

1. Install **Docker Desktop** from
   <https://www.docker.com/products/docker-desktop/>, accept the
   licence, and launch it once so the daemon is running.
2. Attach the **external USB SSD** and get it mounted at
   `/Volumes/sapphire-backup` (Plan 194: the bootstrap script verifies
   this is a REAL mounted volume — device id distinct from the repo's —
   not merely a directory at that path; see § Troubleshooting).
3. Enable **automatic login** for the `sapphire` user in
   System Settings -> Users & Groups -> Automatic Login.

The script detects each of these, reports what's missing, and exits
with clear remediation instructions. Re-run it after every fix.

## Prerequisites

### Hardware

- Mac mini, Apple Silicon (M2 or newer), >= 16 GB RAM, >= 1 TB SSD.
- External USB SSD >= 500 GB, APFS-formatted, mounted at
  `/Volumes/sapphire-backup`.
- UPS (>= 600 VA) strongly recommended. macOS supports UPS shutdown
  signalling via System Settings -> Battery -> UPS.

### macOS

- macOS 14 (Sonoma) or newer.
- Verify Apple Silicon: `uname -m` -> `arm64`.
- Disable auto-updates for macOS and Docker Desktop for unattended
  runs. Re-evaluate before planned maintenance windows.
  - System Settings -> General -> Software Update -> uncheck
    "Install macOS updates" and "Install application updates".
  - Docker Desktop -> Settings -> Software Updates -> uncheck
    "Automatically check for updates".

### Docker Desktop resource config

- RAM: >= 16 GB
- CPUs: >= 8
- Virtual disk: >= 100 GB

Set these in Docker Desktop -> Settings -> Resources before first run.

### User + paths

- User: `sapphire`
- Hostname: `sapphire-staging.local`
- Repo path: `/Users/sapphire/SAPPHIRE_flow` (LaunchAgent plists
  reference this exact path).
- Login credentials for the `sapphire` macOS account live in the
  project OneDrive under `admin/11_secrets` (restricted team access).
  Never commit the password itself — this runbook records only its
  location.

### CAMELS-CH staging

Plan 060 removed the `sapphire_data:/data/raw` mount from the base
compose. The Mac-mini overlay binds `~/camels-ch` into the
`prefect-worker` **read-only** (`/Users/sapphire/camels-ch:/data/raw:ro`)
instead, so the worker cannot download into it — the dataset must be
**pre-staged on the host** at `~/camels-ch/CAMELS_CH/` before
bootstrapping (the worker reads it at `/data/raw/CAMELS_CH`).

Download it with the project's own `camelsch` library, which fetches
the ~1.5 GB dataset from Zenodo (record `7784632`, Höge et al. 2023)
and lays out the directory tree the onboarding flow expects:

```bash
CA="$(uv run --no-project --with certifi python -c 'import certifi; print(certifi.where())')"
export SSL_CERT_FILE="$CA" REQUESTS_CA_BUNDLE="$CA"
uv run --no-project --with camelsch \
  python -c "import camelsch; print(camelsch.download_camels_ch(dest='/Users/sapphire/camels-ch/CAMELS_CH'))"
```

`--no-project --with camelsch` installs only `camelsch` and its
prebuilt-wheel deps into a throwaway environment. A plain `uv run`
would sync the whole project, which builds `exactextract` from an
arm64 source dist needing cmake/libgeos via Homebrew — unavailable to
the unprivileged `sapphire` user on this host (see "Host notes").

The first two lines are **required on this host**: uv-managed
(standalone) Python ships its own OpenSSL and does **not** read the
macOS system CA roots, so `camelsch`'s download fails with
`SSLCertVerificationError: unable to get local issuer certificate`.
Pointing `SSL_CERT_FILE`/`REQUESTS_CA_BUNDLE` at `certifi`'s bundle
fixes it (covers both `urllib`/OpenSSL and `requests` clients). The
exports persist for the rest of the shell session. If you instead see
this error from a *network* (a TLS-inspecting proxy re-signing with
its own root CA), `certifi` won't help — add the org root CA;
`curl -sSI https://zenodo.org/records/7784632` succeeding rules that
out.

Verify before bootstrapping:

```bash
ls ~/camels-ch/CAMELS_CH/        # dataset tree present
du -sh ~/camels-ch               # ~1.5 GB
```

## Install

Provision the [installed host monitor](host-monitor.md) from a clean approved
release before installing or updating LaunchAgents. The watchdog no longer uses
the application's editable `.venv`; its wheel and generated version metadata
must be installed together. Tick startup is checked before agents are replaced.

```bash
cd /Users/sapphire/SAPPHIRE_flow
export RECAP_DG_CLIENT_TOKEN=$(cat secrets/recap_dg_client_token)
export AQUACAST_TOKEN=$(cat secrets/aquacast_token)
./scripts/bootstrap-mac-mini.sh
```

Pin the release with `VERSION=v0.1.402 ./scripts/bootstrap-mac-mini.sh`
for production. If `VERSION` is unset it defaults to `latest` and the
script warns.

Flags:

- `--dry-run` — print each intended command with `would run:`; make
  no changes. Useful for verifying the plan on a dev machine.
- `--uninstall` — boot out **every** `ch.hydrosolutions.*` LaunchAgent
  and `docker compose down` **both** compose projects on this host (the
  SAPPHIRE stack and the Nepal forcing store `sapphire-nepal`), then
  **verify all of it**. Leaves `secrets/`, LaunchAgent plist files and
  every data volume in place so re-install is fast. **Exits 1 and prints
  `uninstall INCOMPLETE` if any part of the teardown could not be
  verified** — see § Uninstall below.
- `--help` — show usage.

### ⛔ BREAKING DEPLOY PREREQUISITE (Plan 162 Phase A) — `secrets/sapphire_backup_db_password`

**The first deploy that includes Plan 162 Phase A WILL FAIL unless this file exists on the host, and it takes
the whole stack down with it, not just backups.** Two independent hard requirements:

- `docker-compose.yml` declares the secret as `file: ./secrets/sapphire_backup_db_password`. Docker Compose
  refuses to start **any** service when a declared secret file is missing — so `up -d` fails outright.
- `docker/bootstrap-roles.sh` requires `SAPPHIRE_BACKUP_DB_PASSWORD_FILE` (`:?`-guarded) and exits 1 if it is
  unreadable, so the `init` service fails and the deploy aborts.

**Create it BEFORE the first `up -d` that carries this change:**

```sh
cd ~/SAPPHIRE_flow
umask 077
openssl rand -base64 32 > secrets/sapphire_backup_db_password
chmod 600 secrets/sapphire_backup_db_password
```

Use **URL-safe** characters if you ever set this by hand rather than generating it — see Plan 161: a `/` in a
generated password is what broke backups on 2026-08-13, and until Plan 161 T2 lands the producer still splices
passwords into URLs without encoding.

`init` picks the file up on the next start and creates/rotates the `sapphire_backup` role from it; no manual SQL
is needed. Rotating it later requires re-running `init` **and recreating `prefect-worker-backup`** — file-backed
Compose secrets do not hot-reload.

### Build-time secrets

Any image build (a first `up -d --build`, or a rebuild after an image
prune) clones the private `hydrosolutions/recap-dg-client` dependency
during `uv sync`, which needs a read-scoped GitHub token. Export it
before building. The forecast worker additionally clones private `aquacast`
and needs `AQUACAST_TOKEN`. Provision both read-scoped tokens in the
git-ignored `secrets/` directory (files chmod 600), or supply them from the
host/CI secret store. Export both before bootstrap, upgrades, or rebuilding
after an image prune:

```bash
export RECAP_DG_CLIENT_TOKEN=$(cat secrets/recap_dg_client_token)
export AQUACAST_TOKEN=$(cat secrets/aquacast_token)
docker compose -f docker-compose.yml -f docker-compose.macmini.yml up -d --build
```

The base `docker-compose.yml` declares `recap_dg_client_token` as an
env-sourced build secret and passes it into all five building services.
`aquacast_token` is also env-sourced, but only the forecast worker receives it:

- `prefect-worker`: `sapphire-flow-aquacast:${VERSION}`, built with
  `WITH_AQUACAST=1` and both secrets; includes aquacast/torch.
- `prefect-worker-ingest`, `prefect-worker-backup`, `api`, `init`:
  `sapphire-flow:${VERSION}`, the shared default image without torch;
  needs only `RECAP_DG_CLIENT_TOKEN` when built separately.

Compose supplies these as BuildKit secrets, not Docker build arguments or
runtime credentials. Never commit token files or values. Both image tags
must be built before migrations during an upgrade; follow
[`cicd.md` § Upgrade procedure](../standards/cicd.md#upgrade-procedure).
The launchd `up -d` wrapper reuses both already-built tags and does not
build, so it needs no build token at boot.

## What the bootstrap does

1. **Arch check** — aborts if not `arm64`.
2. **Docker Desktop presence** — refuses to continue if the daemon
   isn't running.
3. **Homebrew + uv** — installs both if missing (via `brew`).
4. **Repo path check** — warns if not at `/Users/sapphire/SAPPHIRE_flow`.
5. **Secrets** — `mkdir -p secrets && chmod 700`; generates
   `secrets/db_password` with `openssl rand -base64 32` if absent;
   reports whether `secrets/slack_webhook_url` is configured. (Plan 163:
   the dead-man's-switch ping URL, `secrets/deadman_url`, is **not**
   provisioned by this script — it is staged manually by an operator from
   the Healthchecks.io check, same chmod-600/git-ignored convention as the
   Slack webhook. Absent ⇒ the watchdog runs without a heartbeat, no
   error.)
6. **USB disk** — verifies `/Volumes/sapphire-backup` itself is a REAL
   mounted volume: its device id differs from the repo's, and `mount`
   lists a mount point there (Plan 194). Only once that is confirmed does
   the script `mkdir -p` the `pg_dumps/` subdirectory if it isn't there
   yet — a freshly initialised external volume has no `pg_dumps/` until
   something writes to it, and the mount-root check must pass BEFORE that
   `mkdir` runs, never after: `mkdir -p`-ing the full path unconditionally
   is exactly how a Docker-style missing-bind-mount directory ends up on
   the boot disk. A plain directory at the mount-root path — e.g. one
   Docker silently created for a missing bind-mount host path — fails the
   check and aborts the bootstrap; the old sentinel file
   (`.sapphire-backup-volume`) is no longer read as proof of anything.
7. **CAMELS-CH** — verifies `~/camels-ch` exists and is non-empty.
8. **VERSION** — defaults to `latest` if unset (with a warning).
9. **Compose up** — `docker compose -f docker-compose.yml -f
   docker-compose.macmini.yml up -d`.
10. **Health wait** — polls `http://localhost:8000/api/v1/health`
    every 5 s for up to 300 s; breaks when `.status == "ok"`.
11. **LaunchAgent install** — copies the two plists to
    `~/Library/LaunchAgents/` and `launchctl bootstrap`s them.
12. **Summary** — prints stack URLs, health status, LaunchAgent
    listing, next steps.

## Host notes — `sapphire-staging.local` (as-built)

What was actually done on the physical mini, where it diverged from
the generic steps above. Keep this current so the host's real state is
auditable.

### Shared-account Homebrew (resolved 2026-06-22)

Homebrew was already installed on this mini under a **different admin
account** (`sandrohunziker`) and owns `/opt/homebrew`. Running
`brew install …` as `sapphire` fails with *"/opt/homebrew/Cellar is
not writable"*. We deliberately did **not** `chown` the prefix to
`sapphire` — that only moves the breakage to the other user (one Unix
owner per Homebrew prefix). Instead we sidestepped brew entirely, which
the bootstrap supports natively:

- **Docker Desktop** — installed from the `.dmg`
  (<https://www.docker.com/products/docker-desktop/>), *not*
  `brew install --cask docker`. Bootstrap step 2 only checks
  `command -v docker`; it never invokes brew for Docker.
- **uv** — installed via the standalone installer
  (`curl -LsSf https://astral.sh/uv/install.sh | sh`) into
  `~/.local/bin`, *not* `brew install uv`. Ensure `~/.local/bin` is on
  `PATH` (add to `~/.zshrc`) so bootstrap step 3 finds it.

Net effect: with `docker` and `uv` both already on `PATH`, bootstrap
step 3 reports "Homebrew present" / "uv present" and performs **zero**
brew writes — the shared Homebrew under `sandrohunziker` is left
untouched.

### Docker Desktop is per-user

Docker Desktop on macOS initializes per-user. The `sapphire` account
must `open -a Docker` once and complete the first-run privileged-helper
prompt; only then does the `desktop-linux` CLI context and the per-user
socket (`~/.docker/run/docker.sock`) exist. Until that happens,
`docker context ls` shows only `default` (which targets
`/var/run/docker.sock`) and `docker ps` returns *permission denied*.
The first-run helper install needs admin rights — if `sapphire` is a
Standard user, grant it temporary admin (System Settings → Users &
Groups), complete Docker Desktop setup, then demote if desired.

### Docker endpoint contract

`scripts/launchd/docker-endpoint.sh` (Plan 199 T2, salvaged from the
never-merged Plan 158 D8/T4) is the single source of truth for the Docker CLI
binary and daemon socket, **sourced** — not executed — by every launchd
wrapper: `start-sapphire.sh`, `prune-docker.sh`, `run-recap-probe.sh`, and
`run-nepal-forcing.sh`. It defines `DOCKER_BIN` (default
`/usr/local/bin/docker`, the path Docker Desktop symlinks its CLI to) and
exports `DOCKER_HOST` (default `unix:///var/run/docker.sock`). Each wrapper
resolves its own `DOCKER` variable as `${DOCKER_CMD:-${DOCKER_BIN}}` —
`DOCKER_CMD` is the pre-existing test-injection seam
(`tests/unit/ops/test_launchd_prune_docker.py`,
`test_recap_probe_wrapper.py`, `test_start_sapphire_backup_verification.py`),
so a test pointing it at a fake `docker` stub still wins over both the
contract and its override.

A future headless container runtime (no Docker Desktop) repoints both values
via the launchd plist's `EnvironmentVariables`
(`SAPPHIRE_DOCKER_BIN`/`SAPPHIRE_DOCKER_HOST`) with **no script edits** — the
whole point of factoring this out after the recap probe's fork of these two
values drifted and sat dead for 31 days (Plan 132).

A sourced file is invisible to plain `shellcheck` (SC1091 on the `source`
line) — both the pre-commit hook and CI's lint step run `shellcheck -x` for
exactly this reason (see the CI lint table below).

## LaunchAgents

Three agents, user-context (`gui/$(id -u)`):

- **`ch.hydrosolutions.sapphire`** — runs
  `scripts/launchd/start-sapphire.sh` at login. The wrapper waits up
  to 240 s for Docker Desktop to expose its socket (cold-boot on
  Apple Silicon can take 90–120 s for VirtioFS + Linux VM init), then
  `docker compose up -d` with the macmini overlay. `KeepAlive =
  { SuccessfulExit = false }` + `ThrottleInterval = 60` means launchd
  retries after 60 s only if the wrapper exits non-zero (i.e. Docker
  Desktop never came up); it does NOT relaunch after a clean
  `up -d` exit.
- **`ch.hydrosolutions.sapphire-watchdog`** — runs
  `/Users/sapphire/.local/share/sapphire-monitor/run-monitor` every 300 s
  (`RunAtLoad = true`, so the first tick fires on launchd bootstrap
  rather than waiting a full interval). Probes `/api/v1/health`, checks
  `pg_dumps/*.dump` mtimes against a 26 h threshold, and probes three
  independent `/api/v1/health/detail?check_type=...` freshness
  heartbeats — the BAFU forecast collector, the BAFU LINDAS observation
  collector, and (**Plan 116**) the forecast-production cycle itself
  (`check_type=forecast_freshness`, stale after 18 h / CRITICAL when a
  cycle stored zero forecasts) — posting Slack alerts with hysteresis
  (1st failure, every 6th thereafter, and recovery) for each.
  **Plan 194**: also checks, BEFORE the staleness check above, whether
  the backup directory is a real mounted volume distinct from the
  repo's device — a condition freshness cannot see (a stale-looking
  fresh dump can still be sitting on the boot disk). This is a DISTINCT
  alert (`backup volume NOT MOUNTED` / `... VERIFIED`) that fires only on
  TRANSITION, never every tick — a permanently-diskless host (e.g. this
  one, today) would otherwise alert forever and train the operator to
  ignore it.
  Without `secrets/slack_webhook_url` the watchdog runs log-only.
  **Plan 163**: after every tick that completes and persists its state,
  the watchdog also POSTs an empty heartbeat to the dead-man's-switch URL
  in `secrets/deadman_url` (Healthchecks.io) — an unhealthy stack still
  pings (the heartbeat means "the tick ran", not "the stack is healthy");
  a tick that raises before persisting does not, which is the correct
  failure signal. Without `secrets/deadman_url` no ping is attempted, no
  error. See `docs/plans/archive/163-watchdog-deadman-and-http-hardening.md`.
  **Plan 199 T1** (salvaged from the never-merged Plan 158 D14): also checks
  free space on the disk containing `/`, alerting when it drops below **5%
  of that volume's total capacity** — not an absolute byte count, so the
  rule travels to any host size. Same transition-latched shape as the Plan
  194 backup-device check: alerts only on transition (`disk space LOW` /
  `... RECOVERED`), never every tick, with its own persisted counter and
  pending-notification kind independent of every other check. The alert
  message reports both the percentage and the bytes (e.g. "4.1% free (152 GB
  of 3654 GB)") since the percentage alone is not actionable.

  **Plan 195**: also probes `launchctl list` on every tick and alerts on a
  per-label last-exit-status/loaded transition for both installer-managed
  agents below (excluding itself) — see § Launchd agent health (Plan 195)
  under Troubleshooting.
- **`ch.hydrosolutions.sapphire-docker-prune`** — runs
  `scripts/launchd/prune-docker.sh` weekly (`StartCalendarInterval`: Sunday
  04:00 local, off the operational cycle cadence; `RunAtLoad = false`).
  Host-level `docker image prune -a` equivalent (Plan 105 D3) that reclaims
  disk from version-bumped deploy images accumulating on the boot volume,
  protecting rollback-anchor tags. Monitored by the watchdog's Plan 195
  launchd-agent-health check, same as `ch.hydrosolutions.sapphire` above.

### Watchdog log rotation (manual, one-time)

`newsyslog.d` is a system directory, so this step cannot be scripted:

```bash
sudo cp scripts/launchd/newsyslog-sapphire-watchdog.conf \
    /etc/newsyslog.d/sapphire-watchdog.conf
sudo chown root:wheel /etc/newsyslog.d/sapphire-watchdog.conf
sudo chmod 644 /etc/newsyslog.d/sapphire-watchdog.conf
```

Rotation: 7 keeps, 1 MB size threshold, bzip2 compression.

## Post-install verification

From the Mac mini itself:

```bash
curl -s http://localhost:8000/api/v1/health | jq .
# {"status": "ok", "prefect_status": "ok", "checked_at": "..."}

launchctl list | grep hydrosolutions
# PID  Status  Label
# -    0       ch.hydrosolutions.sapphire
# -    0       ch.hydrosolutions.sapphire-watchdog
# -    0       ch.hydrosolutions.sapphire-docker-prune

docker compose -f docker-compose.yml -f docker-compose.macmini.yml ps
# all services healthy
```

The second column above is the **last exit status**, not "is running
now" — a `KeepAlive` agent can show `running` in `launchctl print` while
this column still holds a *previous* invocation's non-zero code. `0`
means either a clean last run or (for a periodic agent) that it has
simply not fired yet — `launchctl` does not distinguish the two.
Non-zero (including a negative value, the negation of a stopping signal)
means the last run failed and is worth investigating even while the
agent is currently running. The watchdog (Plan 195) now checks this
automatically for every installer-managed agent except itself — see
"Watchdog isn't alerting" below for what it reports.

From a team laptop on the office LAN, via SSH tunnel (see below):

```bash
curl -s http://localhost:8010/api/v1/health \
    | jq -e '.status == "ok" and .prefect_status == "ok"'
# true

# Prefect UI: http://localhost:4200 in your browser (also via tunnel)
```

## LAN access (SSH tunnel)

### Network posture

The Mac mini staging stack is LAN-only and serves plain HTTP on the
host. There is no caddy TLS service in this overlay per Plan 046 D1;
public HTTPS is owned by Plan 049. Use the SSH tunnel below for team
laptop access.

On each team laptop, add to `~/.ssh/config`:

```ssh-config
Host sapphire-staging
    HostName sapphire-staging.local
    User sapphire
    LocalForward 8010 localhost:8000
    LocalForward 4200 localhost:4200
```

Then:

```bash
ssh -N sapphire-staging &
curl -s http://localhost:8010/api/v1/health | jq .
open http://localhost:4200   # Prefect UI
```

Ad-hoc (without the SSH config stanza):

```bash
ssh -N -L 8010:localhost:8000 -L 4200:localhost:4200 \
    sapphire@sapphire-staging.local
```

## Dedicated host

The Mac mini is a dedicated SAPPHIRE staging host. Do not run other
projects, personal Docker stacks, or browser sessions on it — port
conflicts, resource starvation, and forgotten-tab battery drain
have all cost us runs in the past.

## Forecast-cycle NWP mode

The Mac mini runs the `forecast-cycle` deployment with NWP enabled.
`docker-compose.macmini.yml` sets
`SAPPHIRE_CONFIG_OVERLAY=/app/config/overlays/mac-mini.toml` and
`SAPPHIRE_REQUIRE_NWP=1` for the `prefect-worker` service only, and
bind-mounts that overlay read-only there. The overlay sets:

```toml
enable_observation_alerts = true

[adapters.weather_forecast]
enabled = true
```

`SAPPHIRE_REQUIRE_NWP=1` makes a disabled weather-forecast adapter a
startup-time configuration error for the forecast worker. The ingest
worker uses the same overlay without that environment guard.

`/data/nwp_grids` is a named Docker volume; `docker/entrypoint.sh`
chowns it to `app:app` on container start, so no host `chown` is needed.
`/tmp/sapphire_nwp` is a 4 GiB sticky tmpfs from the base compose file,
writable by the non-root `app` user and ephemeral per container. Verify
both paths from the running worker with:

```bash
docker compose exec -u app prefect-worker sh -c 'touch /data/nwp_grids/.w /tmp/sapphire_nwp/.w && echo ok && rm /data/nwp_grids/.w /tmp/sapphire_nwp/.w'
```

Run Plan 100 administration checks from the worker environment with
`scripts/forecast_feed_resilience.py` before and after priority reconciliation.
The legacy `scripts/plan100_forecast_feed_resilience.py` command remains a compatible
wrapper with the same flags and output filename. See the
[tooling contract](../standards/security.md#operator-forecast-tooling-isolation) for
STANDARD-only safe headers and standing snapshot's changed class/audit JSON keys. The reconciliation subcommand is dry-run by default; use
`--apply --backup-reference <snapshot> --maintenance-mode-confirmed` only after:

1. The immutable Step 0 snapshot has been captured.
2. `forecast-cycle` and onboarding/model-onboarding deployments are paused.
3. Active forecast/onboarding runs have drained or been intentionally stopped.
4. A fresh database backup reference is recorded.

The script enforces the explicit maintenance-mode confirmation flag, but it
does not pause Prefect deployments itself. Treat the priority reconciliation,
floor audit/backfill verification, and fallback-alert audit as operator-run
deployment checks, not automated application gates.

Plan 100 operator visibility:

- Check `/api/v1/health/detail` or `/health/detail/` for recent
  `pipeline_health` records such as stale NWP grids, dark station
  forecasts, or fallback-only forecast-alert suppression.
- Forecast and model-assignment dashboard surfaces display `skill` /
  `fallback` model-tier badges derived from model ID, not assignment
  priority.
- Station detail displays `no_floor` when no active
  `climatology_fallback` artifact is present. This is a derived badge,
  not a station status or schema column.

## Troubleshooting

### "Docker Desktop did not start within 240s" in `sapphire-flow.log`

**This line is not proof of a VirtioFS cold-boot hang** — that was this
doc's own pre-written diagnosis, and it absorbed the alarm for 119 days
(2026-04-23 to 2026-08-20) while `ch.hydrosolutions.sapphire` failed on
*every single run* (`runs = 768`, `last exit code = 1`) for an unrelated
reason: under launchd's default `PATH=/usr/bin:/bin:/usr/sbin:/sbin`,
`docker info` is not found (`docker` is not on that `PATH`) and returns
exit 127, so the 240 s wait always expires regardless of whether Docker
Desktop is actually running. Nothing before Plan 195 checked the agent's
last exit status, so this went unnoticed behind a green-looking
`docker compose ps`.

Diagnose before assuming either cause:

```bash
launchctl list | grep ch.hydrosolutions.sapphire$
# second column non-zero -> the agent's last run failed; see below
tail -50 ~/Library/Logs/sapphire-flow.log
# "docker: command not found" or exit 127 -> the PATH issue, not VirtioFS
```

If Docker Desktop is genuinely not running yet (the VirtioFS case):

1. `open -a Docker` from Terminal (or the Dock icon).
2. Wait for the green "running" indicator.
3. `launchctl kickstart -k gui/$(id -u)/ch.hydrosolutions.sapphire`
   to retry the main agent immediately (otherwise it retries after
   the 60 s throttle).

If `docker` is simply missing from launchd's `PATH`, fixing
`start-sapphire.sh`'s `PATH` is a separate, out-of-scope two-line PR —
report it rather than repeating the VirtioFS steps above, which will not
help. Either way, the watchdog (Plan 195) now alerts once when this
agent's last exit status goes non-zero and once when it recovers — do
not rely on this doc section alone to notice the failure.

### Nightly database dump deadline

The nightly `backup-database` flow allows `pg_dump` up to **2 hours**
(`DUMP_TIMEOUT_S = 7200` in `flows/backup.py`), increased from 30 minutes
as an interim limit after completed dumps approached that ceiling. This
bounds the dump subprocess, not the entire flow. Reassess the limit using
observed runtime and resource use after deployment.

Credentials, validation and partial-file cleanup are unchanged. Since 2026-12-15 the
nightly dump is a **slim dump**: it keeps one copy (two while a new one is written) and contains no
weather forecasts and no forecast-evidence data (six tables, listed in `docs/standards/cicd.md`
§ Nightly database dump). The evidence and publication-proof dump is the separate protected
`backup-<UUID>.dump`; its tooling retains its existing deadlines. This host has no separate backup
volume: dumps land on the internal disk. A longer deadline does not establish independent storage or
restore readiness: verify the backup destination and a current restore point before a database upgrade.

**Deploy checklist for the slim nightly dump (once per host):**

1. Confirm a current protected backup (`evidence_backup_host health`) before deleting anything.
2. Delete the old full `sapphire_*.dump` files by hand. The headroom check requires the newest existing
   dump x 2 free (212 GB needs 424 GB free); the run fails loudly otherwise.
3. Recreate the backup worker with the updated compose files so it mounts the host overlay
   (`SAPPHIRE_CONFIG_OVERLAY`), and let `init` re-register: it drops the stored `keep_count`
   deployment parameter (this host has 2), so the overlay's `[backup] keep_count = 1` applies.
4. After the next 02:00 run, check `backup.completed` shows `retained_count=1` and the excluded tables.

Re-registration (including `init`) preserves the existing `backup-database` parameters such as
`backup_dir`, but drops `keep_count` and `exclude_table_data`: what the nightly dump keeps and skips is
declared in `config/overlays/mac-mini.toml` under `[backup]` (keep 1, the six default tables). Reducing retention does not replace verifying a
restore point first.

`scripts/restore-rehearsal.sh` records its newly created container ID in a private
Docker cidfile. All subsequent operations use that ID. Exit and handled INT/TERM/HUP
signals remove only the owned container and its anonymous volumes (`docker rm -f -v`),
not named volumes. A name collision cannot authorize deletion. Missing ownership or
failed teardown reports failure and retains the cidfile directory for inspection;
never delete a container by name to resolve uncertainty. SIGKILL, host/daemon loss,
and interruption before Docker records ownership still require operator recovery.

Fast backups and emergency recovery within hours remain goals, not measured guarantees.
End-to-end restore timing must include service activation and a usable forecast service;
the numerical target is not yet settled. Neither the dump timeout nor a bounded
rehearsal proves that recovery time. Deployment-sized restores need separate approval,
Docker VM disk/resource checks, and timed evidence; local copies do not protect against
loss of the server or its storage device.

### USB disk not detected / not verified

Bootstrap step 6 (Plan 194) rejects `/Volumes/sapphire-backup` unless it
is a REAL mounted volume — a plain directory there (e.g. Docker's
auto-created bind-mount host path for a disk that was never attached) is
NOT accepted, even if it looks fine. Diagnose with:

```bash
diskutil list external          # empty -> no external disk attached at all
mount | grep sapphire-backup    # nothing -> not mounted
stat -f %d /Volumes/sapphire-backup /Users/sapphire
# same number for both -> same device: NOT a distinct volume
```

Reattach the USB SSD. If macOS didn't automount it:

```bash
diskutil list
diskutil mount /dev/disk<N>s<M>    # from the listing above
```

`touch`-ing a sentinel file no longer helps — the check now verifies a
real mounted device, not a marker file. You do **not** need to
`mkdir -p pg_dumps` yourself on a freshly initialised disk: once
`mount | grep sapphire-backup` shows the volume mounted with a distinct
device id, bootstrap creates `pg_dumps/` itself. Re-run
`./scripts/bootstrap-mac-mini.sh` once the volume is mounted.

start-sapphire.sh (the launchd stack-start wrapper) runs this same check
on every boot but, per Plan 194 D3, never blocks the stack on it — an
absent backup disk must not also cause a forecasting outage. It warns to
stderr — which launchd routes to the stack-start log — and proceeds; the
watchdog (below) is what actually alerts on the condition.

Then recreate the container that actually owns the backup bind mount —
`prefect-worker-backup` (Plan 162 D2), **not** `prefect-worker`: the USB
SSD is bound into `prefect-worker-backup`'s `/data/backups`
(`docker-compose.macmini.yml`); force-recreating the wrong container
leaves the backup worker running against its pre-remount bind, so nightly
dumps keep landing wherever they were before you fixed the mount, even
though the watchdog may already report `VERIFIED`.

```bash
docker compose -f docker-compose.yml -f docker-compose.macmini.yml \
    up -d --force-recreate prefect-worker-backup
```

Confirm the recreated container actually sees the new mount before
trusting the next nightly backup:

```bash
docker compose -f docker-compose.yml -f docker-compose.macmini.yml \
    exec prefect-worker-backup sh -c 'stat -c %d /data/backups; stat -c %d /'
# the two device ids must differ — same number means the container is
# still (or again) writing to a path that resolves to the boot disk.
```

Backup-worker memory is declared in `docker-compose.macmini.yml`
(`mem_limit: 2g`, `memswap_limit: 4g`) because the nightly dump is ~125 GB and the
base 512m is too small. Never set it with `docker update`: a recreate reverts it
silently. After any deploy, confirm it:

```bash
docker inspect sapphire_flow-prefect-worker-backup-1 \
    --format 'mem={{.HostConfig.Memory}} swap={{.HostConfig.MemorySwap}}'
# expect mem=2147483648 swap=4294967296
```

### Stack won't come up

```bash
docker compose -f docker-compose.yml -f docker-compose.macmini.yml logs
```

Common causes:

- `secrets/db_password` missing or empty — re-run bootstrap.
- `~/camels-ch` missing — re-extract CAMELS-CH.
- Port 8000 already in use — stop the other process or reboot.
- Docker Desktop running low on RAM/disk — bump the resource limits.

### LaunchAgent isn't firing

```bash
launchctl list | grep hydrosolutions        # is it loaded?
launchctl print gui/$(id -u)/ch.hydrosolutions.sapphire | head -40
tail -50 ~/Library/Logs/sapphire-flow.log
```

`launchctl list`'s second column is the label's **last exit status**
(`0` = last run succeeded or has not yet run; non-zero, including
negative — the negation of a stopping signal — = last run failed). A
missing row for a label that should be loaded is worse than a non-zero
status: it means the agent was booted out entirely. `launchctl print`,
used above for its human-readable detail, is explicitly NOT a documented
format (`launchctl(1)`: "Do NOT rely on the structure or information
emitted for ANY reason") — the watchdog (Plan 195) parses `list` instead,
never `print`.

To force a reload:

```bash
launchctl bootout gui/$(id -u)/ch.hydrosolutions.sapphire \
    ~/Library/LaunchAgents/ch.hydrosolutions.sapphire.plist
./scripts/launchd/install-launchd.sh
```

### Watchdog isn't alerting

```bash
tail -100 ~/Library/Logs/sapphire-watchdog.log
```

Look for `pipeline.health_check_completed` every 5 min. If you see
`watchdog.slack_skipped_log_only`, Slack isn't wired up:

```bash
echo 'https://hooks.slack.com/services/...' > secrets/slack_webhook_url
chmod 600 secrets/slack_webhook_url
launchctl kickstart -k gui/$(id -u)/ch.hydrosolutions.sapphire-watchdog
tail -f ~/Library/Logs/sapphire-watchdog.log
```

You can simulate a failure by stopping the API:

```bash
docker compose -f docker-compose.yml -f docker-compose.macmini.yml \
    stop api
# wait 5 min for the next watchdog tick; Slack alert should arrive
```

**Launchd agent health (Plan 195):** every tick also checks the last
exit status of each installer-managed agent — currently
`ch.hydrosolutions.sapphire` and `ch.hydrosolutions.sapphire-docker-prune`
(the watchdog excludes itself; Plan 163's dead-man switch covers that).
Look for `watchdog.launchd_probe_completed` (per-label verdict:
`ok`/`failing`/`absent`/`unknown`) every tick, and
`watchdog.launchd_agent_failing_alert` /
`watchdog.launchd_agent_recovery_alert` on a transition — exactly once
each way, not every tick, even while an agent stays broken. An agent
that has been **booted out of launchd entirely** (`absent`) alerts too,
same as a non-zero exit status — an unloaded agent is not silence, it is
the loudest version of this failure. If `launchctl` itself cannot be read
(missing, timed out, or unparseable output — 5 s timeout,
`LAUNCHD_PROBE_TIMEOUT_S`), look for
`watchdog.launchd_probe_unreadable_alert` /
`watchdog.launchd_probe_recovery_alert` instead — a separate,
separately-latched condition from any individual agent's status, so a
dead probe cannot look like "no agents failing".

### Dead-man's switch isn't pinging (Plan 163)

```bash
tail -100 ~/Library/Logs/sapphire-watchdog.log
```

Look for `watchdog.deadman_ping_attempted pinged=True` on every tick. If
you see `watchdog.deadman_ping_skipped_no_url`, `secrets/deadman_url`
isn't configured:

```bash
echo 'https://hc-ping.com/<your-check-uuid>' > secrets/deadman_url
chmod 600 secrets/deadman_url
launchctl kickstart -k gui/$(id -u)/ch.hydrosolutions.sapphire-watchdog
tail -f ~/Library/Logs/sapphire-watchdog.log
```

If `pinged=False` (the ping was attempted but failed — not the same as
"no URL configured"), diagnose egress before assuming the watchdog is at
fault: a blocked ping and a dead watchdog are indistinguishable from the
Healthchecks.io side (both produce silence), so **check egress first**:

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST --max-time 10 \
    "$(cat secrets/deadman_url)"
# 200 => network is fine, the watchdog itself is the problem
# anything else => egress, not the watchdog (proxy, TLS interception, allow-list)
```

To rehearse the actual alert path, stop the watchdog LaunchAgent and
confirm Healthchecks.io reports DOWN within its configured grace period
(5 min period / 15 min grace as configured 2026-08-16), in **both** Slack
and email:

```bash
launchctl bootout gui/$(id -u)/ch.hydrosolutions.sapphire-watchdog
# wait past the grace period; confirm DOWN notification in Slack + email
launchctl bootstrap gui/$(id -u) \
    ~/Library/LaunchAgents/ch.hydrosolutions.sapphire-watchdog.plist
# confirm recovery
```

### Direct-invoke flows (Plan 060 D4)

Some flows can't be triggered through the Prefect UI because their
inputs are not JSON-serialisable (`MeteoSwissNwpAdapter`,
`forcing_source`, model objects). Invoke via:

```bash
docker compose -f docker-compose.yml -f docker-compose.macmini.yml \
    exec -T prefect-worker python -c "<flow_invocation>"
```

Canonical templates:

- `forecast-cycle` — see `docs/plans/060-...md` §T4.
- `onboard-model` (non-empty) — TODO: add template here once the
  adapter-registry pattern is decided.
- `train-models` (non-empty) — TODO: same.

### Operator scripts (Plan 218)

A curated set of operator CLIs ships inside the runtime image at
`/app/scripts` — `import_caravan_attributes.py`, `onboard.py`,
`backfill_meteoswiss_history.py`, `backfill_era5_land_history.py`,
`validate_forcing_reference.py`, and `create_station_group.py` (see
`docs/plans/218-ship-operator-scripts-in-the-image.md` D1/D2 for what's
excluded and why; this is not all of `scripts/`).

**`docker compose exec` bypasses this image's `ENTRYPOINT`**
(`docker/entrypoint.sh`), which is where `DATABASE_URL` gets assembled from
`DATABASE_URL_TEMPLATE` + the DB password secret, and where the process
drops from root to the `app` user via `gosu`. All six scripts require
`DATABASE_URL` and exit before doing anything real without it — `--help`
looks fine because argparse exits inside `parse_args()`, before that check
ever runs, which silently masks the gap. Always invoke through the
entrypoint explicitly:

```bash
docker compose -f docker-compose.yml -f docker-compose.macmini.yml \
    exec -T prefect-worker /entrypoint.sh python /app/scripts/onboard.py --help
```

The same form is required for a real (non-`--help`) invocation — plain
`exec -T prefect-worker python …` will fail with "DATABASE_URL environment
variable is not set" even though the container has a live DB connection,
because that connection only gets assembled by the entrypoint the plain
form skips.

`import_caravan_attributes.py` additionally needs its input parquet
bind-mounted into a one-off container — see
`docs/plans/archive/188-caravan-statics-operational-import.md` §T4 for that
recipe (it is not satisfied by this plan alone).

`create_station_group.py` also requires `SAPPHIRE_CONFIG`, respecting
`SAPPHIRE_CONFIG_OVERLAY`. `--tenant CODE` and `--network NETWORK` are both
required (no default tenant or network); the merged `[deployment]` must list
the tenant in `writable_tenants` or declare `global_admin = true`, otherwise the
run is refused before any write. Re-running with an existing group name in that
tenant joins it (adds only missing members). A station of another tenant is
reported as `OTHER TENANT` and nothing is written; an unknown code prints a hint
listing the tenant's known networks. `--operator`
overrides only the audit label, never authority. Missing/invalid configuration
fails closed. Dry runs write nothing, including no audit rows. A `--tenant` outside
the host's `writable_tenants`, or an unknown tenant code, is refused before any
write (error on stderr, exit 1, no audit row). Successful group/member changes and their audit entry commit together.

## Upgrade procedure

```bash
cd /Users/sapphire/SAPPHIRE_flow
git pull
export RECAP_DG_CLIENT_TOKEN=$(cat secrets/recap_dg_client_token)
export AQUACAST_TOKEN=$(cat secrets/aquacast_token)
./scripts/bootstrap-mac-mini.sh
```

The script is idempotent: it re-runs compose `up -d` (which picks up
the new image) and re-bootstraps the LaunchAgents to apply any plist
changes.

For a version-pinned upgrade:

```bash
VERSION=v0.1.410 ./scripts/bootstrap-mac-mini.sh
```

## Uninstall

```bash
./scripts/bootstrap-mac-mini.sh --uninstall
```

Boots out **every** `ch.hydrosolutions.*` LaunchAgent, runs `docker
compose down` on **both** compose projects on this host, and then
**verifies** that each of those things actually happened. Leaves
secrets, LaunchAgent plist files and all data volumes in place.

### The two compose projects

| Project | Brought down with | What it is |
|---|---|---|
| `sapphire_flow` (default) | `-f docker-compose.yml -f docker-compose.macmini.yml down` | the Swiss stack |
| `sapphire-nepal` | `-p sapphire-nepal down` | the standing Postgres for the Nepal 12300 gateway-forcing feed (`docs/operations/nepal-forcing-runbook.md`) |

`--uninstall` boots out `ch.hydrosolutions.sapphire-nepal-forcing`, so it
already reaches into that subsystem. Stopping the timer while its database
keeps running leaves exactly the half-true "torn down" state this check
exists to remove — the banner would say every container is verified gone
while `sapphire-nepal-postgres-1` is still up, and the full-wipe steps below
would run against a live Postgres. So the store is torn down too, and
verified the same way.

**Neither project is brought down with `-v`.** The Nepal data lives in the
named volume `sapphire-nepal_nepal_pgdata`, which survives; one

```bash
docker compose -p sapphire-nepal -f docker-compose.nepal-forcing.yml up -d
```

from `/Users/sapphire/SAPPHIRE_flow` brings the store back. Dropping the
volume stays an explicit, destructive step in the feed's own runbook
(`docs/operations/nepal-forcing-runbook.md` § Uninstall).

The Nepal project is addressed by **project name with no `-f`**: Compose v2
rebuilds a project from its container labels, so the teardown needs neither
the compose file's `secrets: file: ./secrets/nepal_db_password` declaration
nor the runbook's working-directory rule.

### The LaunchAgents covered

The labels covered are the three `scripts/launchd/install-launchd.sh`
installs plus the two installed by hand from their own runbooks — all
five run on this host:

| Label | Installed by |
|---|---|
| `ch.hydrosolutions.sapphire` | `install-launchd.sh` |
| `ch.hydrosolutions.sapphire-watchdog` | `install-launchd.sh` |
| `ch.hydrosolutions.sapphire-docker-prune` | `install-launchd.sh` |
| `ch.hydrosolutions.sapphire-recap-probe` | `docs/operations/recap-probe-runbook.md` |
| `ch.hydrosolutions.sapphire-nepal-forcing` | `docs/operations/nepal-forcing-runbook.md` |

Any other `~/Library/LaunchAgents/ch.hydrosolutions.*.plist` found on the
host is booted out too — under the label its **filename** carries, which is
the convention every plist this repo installs follows — and a final
`launchctl print gui/$(id -u)` sweep of the same domain the bootouts
addressed catches labels the script does not know about, including one whose
internal `<Label>` differs from its filename.

> The sweep enumerates `gui/$(id -u)`, not the calling session's domain,
> because that is the domain the bootouts addressed. `launchctl list` answers
> for whatever domain the shell is in — over SSH with no console login that
> is a *different* launchd — so a `list` sweep could report "clean" about a
> domain nothing was ever unloaded from. (Plan 195's watchdog probe keeps
> using `launchctl list`: it parses per-label exit statuses, which `print`'s
> undocumented format cannot be trusted for. This sweep locates one named
> block and greps that; an unparsable dump is reported as UNKNOWN rather than
> guessed at, so a format change costs a re-run, never a wrong verdict.)

> 🔎 **The sweep reads the `services` block only — deliberately.** A
> `launchctl print gui/<uid>` dump also carries a `disabled services = { … }`
> table: the persisted per-user override database at
> `/var/db/com.apple.xpc.launchd/disabled.<uid>.plist`. `install-launchd.sh`
> writes an entry there for every label it installs (`launchctl enable
> gui/<uid>/<label>`) and **`launchctl bootout` never removes it** — it
> outlives the job being unloaded, the plist being deleted, and a reboot.
> Measured 2026-09-18: `ch.hydrosolutions.sapphire-watchdog` was unloaded,
> absent from `launchctl list` and had no plist, yet was still listed there.
> A sweep over the whole dump would therefore report `uninstall INCOMPLETE`
> after every *successful* teardown. If you want to clear those override
> entries by hand, `launchctl disable gui/$(id -u)/<label>` flips one and
> `sudo rm /var/db/com.apple.xpc.launchd/disabled.$(id -u).plist` (then
> reboot) clears the table — neither is needed for a clean uninstall.

**What the verification does not cover.** The checks are launchd
registrations and the two compose projects. But
`scripts/launchd/run-nepal-forcing.sh` does its work in a `docker run --rm`
one-shot, which is **outside** either compose project and unnamed, so
`docker compose ps` cannot see it. Tearing
down mid-cycle can leave that container running while `--uninstall` exits 0;
the completion banner says so, and `docker ps` is the check. There is nothing
stable for the script to match on, so the scope is stated rather than
widened.

> ⚠️ **`--uninstall` halts Nepal data collection.** The last two labels are
> not part of the Swiss stack: `sapphire-nepal-forcing` drives the
> operational forcing feed for HRU 12300 and `sapphire-recap-probe` polls
> the recap gateway. Booting them out **stops ingest for as long as the host
> is down**. Whether the missed days can be recovered afterwards is *not*
> guaranteed: Gateway retention is intermittent and explicitly **not** a
> simple sliding window — it has been observed backfilling cycles that hard-
> failed hours earlier (see `docs/operations/nepal-forcing-runbook.md`
> § the 2026-08-20 observations). Re-run the feed and check coverage rather
> than assuming either that the gap healed or that it is permanent.
>
> It also brings the forcing feed's **database** down (`docker compose -p
> sapphire-nepal down`, no `-v`, so the data is kept), so nothing is left
> half-running behind a stopped timer.
>
> If you only mean to rebuild the Swiss stack, do not use `--uninstall`:
> boot out the three `install-launchd.sh` labels yourself, leave these two
> running, and leave the `sapphire-nepal` project alone.

### ⛔ `uninstall INCOMPLETE` (exit 1)

**This is a behaviour change.** `--uninstall` used to print `uninstall
complete` and exit 0 no matter what happened. It now exits **1** and
prints

```
[bootstrap] FAIL uninstall INCOMPLETE — the stack did not verifiably stop (see above).
[bootstrap] FAIL Do NOT treat this host as torn down.
```

whenever any of these could not be *positively verified*:

| Symptom in the output | What it means | What to do |
|---|---|---|
| `launchd job still registered after bootout: <label>` | the job is still loaded | re-run `launchctl bootout gui/$(id -u)/<label>`; the reason `launchctl` gave is printed on the next line |
| `and its plist is already gone` | the plist was deleted while the job was still loaded — it cannot be booted out via its file any more | boot it out **by label**: `launchctl bootout gui/$(id -u)/<label>` |
| `docker compose down failed (<project>)` | `down` returned non-zero for that project | read the docker error above it; **most commonly Docker Desktop is not running** |
| `containers still running after 'docker compose down'` | `docker compose ps -q -a` still lists containers (running **or** stopped-but-not-removed) | `docker compose ... down --remove-orphans`, then re-run `--uninstall` |
| `could not verify containers were stopped` | `docker compose ps` itself failed — the state is **UNKNOWN**, not clean | start Docker Desktop and re-run; the docker error is printed |
| `hydrosolutions launchd jobs STILL registered after teardown` | the `launchctl print gui/$(id -u)` sweep found a job **in the domain's `services` table** that the per-label loop missed | boot it out by label, then re-run |
| `could not read the 'services' block out of 'launchctl print …'` | the sweep could not extract a COMPLETE top-level `services` table — **UNKNOWN**, not clean. The next line reads `the services-block extractor exited N.` | **Exit 1** — either the dump had no `services` table (`launchctl print`'s undocumented format changed) or the table opened and never closed (a TRUNCATED dump; the rows past the cut are invisible, so a partial read must not pass as clean). Run `launchctl print gui/$(id -u)` by hand: a whole table means the earlier dump was truncated, so just re-run `--uninstall`; no table at all means the format changed, so file it. **Exit 127 or 126** — `awk` was not on `PATH` (127) or is there but not executable (126); fix the environment, do not re-run blindly. **Any other code** — read it before assuming either |
| `could not search the launchd services list (grep exited N)` | `grep` failed the *search* (exit > 1), which is not the same as finding nothing — **UNKNOWN**, not clean | re-run; if it persists, check the `grep` on `PATH` |
| `could not verify launchd job was unloaded: <label>` | `launchctl print` exited non-zero for a reason that is **not** "no such service" — the query failed, so the job's state is **UNKNOWN**, not gone | run `launchctl print gui/$(id -u)/<label>` by hand and read the error; then re-run |
| `could not enumerate launchd jobs` | `launchctl print gui/$(id -u)` failed — **UNKNOWN**, not clean | run it by hand. `Could not find domain` means this session has no `gui/<uid>` domain to enumerate (typically SSH with nobody logged in at the console): log in at the console, or run under a session that resolves it, and re-run |
| `could not determine the current uid` | `id -u` returned nothing, so there is no `gui/<uid>` domain to address at all | fix the environment (a broken `PATH` or a shadowed `id` will do it) and re-run; nothing was verified |

**If Docker Desktop is already stopped, `docker compose down` fails and the
teardown correctly reports INCOMPLETE.** That is not a false alarm: with the
daemon down the script cannot prove the containers are gone. Start Docker
Desktop and re-run `--uninstall`, or accept the launchd half only and verify
the containers by hand once the daemon is back.

Do **not** run the full-wipe commands below until `--uninstall` exits 0 —
deleting the plist of a still-loaded job leaves it firing with no file to
boot it out from, which is the exact failure this check exists to prevent.

For a full wipe, **after a clean (exit 0) uninstall**:

```bash
rm -f ~/Library/LaunchAgents/ch.hydrosolutions.*.plist
rm -rf ~/SAPPHIRE_flow/secrets
```

`--uninstall` never deletes a data volume. To drop the Nepal forcing data as
well — **irreversible** — follow
`docs/operations/nepal-forcing-runbook.md` § Uninstall.

## Cross-references

- Operational validation: `docs/plans/046-mac-mini-staging-deployment.md`
  Stream D.
- v0 scope + simplifications: `docs/v0-scope.md`.
- Secrets model: `docs/standards/security.md` § Secrets management
  (Slack is a host-process secret, not a Docker secret).
- Compose topology: `docs/standards/cicd.md` § Config overlays.
- Logging conventions: `docs/standards/logging.md`.
