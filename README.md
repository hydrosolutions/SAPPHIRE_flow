# SAPPHIRE Flow

[![CI](https://github.com/hydrosolutions/SAPPHIRE_flow/actions/workflows/ci.yml/badge.svg)](https://github.com/hydrosolutions/SAPPHIRE_flow/actions/workflows/ci.yml)
[![Integration (nightly)](https://github.com/hydrosolutions/SAPPHIRE_flow/actions/workflows/integration-nightly.yml/badge.svg)](https://github.com/hydrosolutions/SAPPHIRE_flow/actions/workflows/integration-nightly.yml)
[![Python](https://img.shields.io/badge/python-%E2%89%A53.12-blue)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Code style: ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://github.com/astral-sh/ruff)
[![Managed with uv](https://img.shields.io/badge/managed%20with-uv-261230.svg)](https://docs.astral.sh/uv/)

<!-- Uncomment when the repository becomes public (these badges require shields.io to query the GitHub API, which fails on private repos):
[![GitHub release](https://img.shields.io/github/v/release/hydrosolutions/SAPPHIRE_flow)](https://github.com/hydrosolutions/SAPPHIRE_flow/releases)
[![Last commit](https://img.shields.io/github/last-commit/hydrosolutions/SAPPHIRE_flow)](https://github.com/hydrosolutions/SAPPHIRE_flow/commits/main)
[![Open issues](https://img.shields.io/github/issues/hydrosolutions/SAPPHIRE_flow)](https://github.com/hydrosolutions/SAPPHIRE_flow/issues)
-->

Operational hydrological forecasting system. Ingests weather and station data, runs ensemble forecast models, checks alert thresholds, and serves results via a REST API.

**[Documentation](https://hydrosolutions.github.io/SAPPHIRE_flow/)** · Guides for forecasters, hydrologists, and technical operators. [Local preview](docs/site/README.md)

## Choose your path

| I want to… | Start here | What it is for |
|---|---|---|
| Read station data and forecasts | [API guide](docs/api/README.md) | Read-only requests, authentication, examples and interpreting results. |
| Run SAPPHIRE Flow locally | [Developer quick start](#developer-quick-start) | Development on your own machine, with public Swiss demo data. |
| Deploy it on a server | [Deployment quick-start](docs/deployment-quickstart.md) | Create private deployment inputs from generic examples, reuse neutral defaults and check desired configuration; launching remains separate. |
| Onboard new stations | [Onboard stations: the guide](docs/operations/onboarding-start-here.md) | Adding your organization's stations to an existing deployment, step by step. |
| Get basins for my stations (hydromet admin, not a developer) | [Get approved basins](docs/operations/basin-operator-runbook.md#get-approved-basins-admin-checklist) | The first onboarding step: extract or attach the catchments of your stations and have a hydrologist approve them. Check "Before you start" there first. |

## Maintenance Status

🟢 **Active** – Developed & maintained by [hydrosolutions](https://github.com/hydrosolutions)

> ### ⚠️ There is no production deployment of this system.
>
> **Every running instance is a development or test deployment**, including the Swiss one on the
> staging host. It is a **sandbox: it can be wiped and rebuilt**, and its data is not used
> operationally.
>
> ⛔ **Do not classify work as high-risk on the grounds that "it runs against the live
> deployment".** Owner rulings:
> [2026-09-10](docs/plans/264-qc-rules-select-on-network.md) (*"the Swiss deployment is a sandbox,
> not production"*; that framing *"overstated"*) and 2026-09-23. The risk triggers in
> [the project safeguards](AGENTS.md#project-safeguards) still apply on their own merits — a migration is still a
> migration — but the deployment being live is not one of them.
>
> ⚠️ **Two qualifications, so this is not read wider than it is.** *(a)* Quality-control flags are
> expected to be freely re-writable on the test deployment, but that is an **assumption pending
> confirmation**, not a capability — see `docs/v1-scope.md` § QC posture point 6; today a changed
> verdict cannot be undone. *(b)* One live consumer does exist: observation alerts are enabled on
> the staging host, so fleet-wide changes must still be checked against that path.
>
> **When this stops applying** is a state, not a date: the stricter consumer policy begins when
> quality control is fine-tuned, and operational use when the owner says the data has become
> operational — neither is tied to the v1.0 release.

## Vision

SAPPHIRE Flow turns public weather and river data into **operational, reviewable
ensemble flood forecasts** for national hydrological services. The system ingests
NWP forcing and station observations, runs ensemble forecast models per station (or
station group), checks alert thresholds, and serves results through a REST API with
an optional forecaster review dashboard. It runs on Docker Compose on a single VM and
is designed to scale from a handful of gauges to ~1000 stations across deployments.

The work proceeds in phases:

- **v0 (now)** — a working end-to-end pipeline on Swiss public data (MeteoSwiss
  ICON-CH2-EPS, BAFU/SwissMetNet stations via LINDAS, CAMELS-CH attributes) with
  simple models, to validate the architecture before field deployment.
- **v1 (target Oct 2026)** — Nepal DHM deployment (ECMWF IFS, DHM stations, ERA5-Land,
  elevation-band NWP extraction).

The authoritative vision and locked design decisions live in
[`docs/architecture-context.md`](docs/architecture-context.md) (full v1 reference) and
[`docs/v0-scope.md`](docs/v0-scope.md) (what v0 builds and in what order — overrides the
architecture doc wherever they differ).

## Engineering standards

All contributions adhere to the standards below. Read the relevant one before working
on its subsystem:

- [Conventions](docs/conventions.md) — naming, patterns, error handling
- [Agent guidelines](AGENTS.md) — global-skill policy and project safeguards
- [Type & Protocol spec](docs/spec/types-and-protocols.md) — authoritative type definitions
- [CI/CD](docs/standards/cicd.md) — Docker topology, named volumes, health checks, deployment
- [Security](docs/standards/security.md) — secrets, container hardening, auth, OWASP
- [Orchestration](docs/standards/orchestration.md) — Prefect 3 flows, scheduling, concurrency
- [Logging](docs/standards/logging.md) — structlog config, context fields, event naming
- [Pyright](docs/standards/pyright.md) — type-checking ratchet policy
- [WMO](docs/standards/wmo.md) — WMO publications mapped to forecast/QC/alert subsystems

## Requirements

- Docker >= 24, Docker Compose v2
- [uv](https://docs.astral.sh/uv/) >= 0.5
- Python 3.12+

## Developer quick start

This is the local development path. It runs SAPPHIRE Flow as a **demo** on your machine using publicly available Swiss data (CAMELS-CH stations, MeteoSwiss ICON-CH2-EPS forecasts, BAFU observations). To deploy on a server, see the [deployment quick-start](docs/deployment-quickstart.md). To onboard stations of your own organization, see [Onboard stations: the guide](docs/operations/onboarding-start-here.md).

### 1. Create secrets

Secrets live outside the repository at `~/.config/sapphire-flow/secrets/` (dev). A gitignored symlink in the repo lets Docker Compose find them. In production, Docker secrets mount files at `/run/secrets/<name>` — see [security standards](docs/standards/security.md) for the full model.

```bash
mkdir -p ~/.config/sapphire-flow/secrets
openssl rand -base64 24 > ~/.config/sapphire-flow/secrets/db_password
ln -s ~/.config/sapphire-flow/secrets secrets
```

### 2. Start the database

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d postgres
```

This starts PostgreSQL (PostGIS) on **localhost:5438** with the `sapphire` database and user.

Dev overlay port mapping (to avoid conflicts with other local services):

| Service | Host port | Container port |
|---|---|---|
| PostgreSQL | 5438 | 5432 |
| Prefect UI | 4200 | 4200 |
| API | 8010 | 8000 |

### 3. Install Python dependencies

```bash
uv sync
```

Then register the pre-commit hooks so lint/format/secret checks run
on every `git commit`, the pyright ratchet runs before `git push`, and
the unpushed-commits-on-`main` nudge runs after each commit:

```bash
uv run pre-commit install --hook-type pre-commit --hook-type pre-push --hook-type post-commit
```

**Upgrading an existing clone:** if you set this up before 2026-08-24,
re-run the command above once — `pre-commit install` only registers the
hook types you pass it explicitly, so an older two-type install will not
pick up the new `post-commit` hook on its own.

If `pre-commit install` errors with `Cowardly refusing to install hooks
with core.hooksPath set`, run `git config --unset-all core.hooksPath`
first — some IDEs (and tools like `husky`) set that key automatically.
See [Contributor setup and local checks](docs/standards/cicd.md#contributor-setup-and-local-checks) for the full hook policy.

### 4. Run database migrations

```bash
DB_PASS=$(cat secrets/db_password)
DATABASE_URL="postgresql+psycopg://sapphire:${DB_PASS}@localhost:5438/sapphire" \
  uv run alembic upgrade head
```

### 5. Load the demo stations (the Swiss onboarding route)

This is the automated onboarding route for Swiss stations, using public CAMELS-CH data: it loads stations and their data into the database so the demo has something to run on. It is also the worked example of station onboarding. To onboard the stations of your own organization, follow [Onboard stations: the guide](docs/operations/onboarding-start-here.md).

Downloads the CAMELS-CH dataset (~250 MB) and loads stations into the database:

```bash
DB_PASS=$(cat secrets/db_password)
DATABASE_URL="postgresql+psycopg://sapphire:${DB_PASS}@localhost:5438/sapphire" \
  SAPPHIRE_ENV=dev \
  uv run python scripts/onboard.py --download
```

To onboard a single station for quick testing:

```bash
DB_PASS=$(cat secrets/db_password)
DATABASE_URL="postgresql+psycopg://sapphire:${DB_PASS}@localhost:5438/sapphire" \
  SAPPHIRE_ENV=dev \
  uv run python scripts/onboard.py --download --basin-ids 2004
```

Data is stored outside the repository at the location resolved by `SAPPHIRE_DATA_DIR` (defaults to the platform data directory, e.g. `~/Library/Application Support/sapphire-flow` on macOS).

### 6. Run tests

```bash
uv run pytest
```

## Environment variables

| Variable | Required | Default | Description |
|---|---|---|---|
| `DATABASE_URL` | Yes (scripts/tests) | -- | psycopg connection string |
| `SAPPHIRE_CONFIG` | No | built-in Swiss defaults | Path to deployment config TOML |
| `SAPPHIRE_DATA_DIR` | No | platform data dir | Root for raw data, artifacts, cache |
| `SAPPHIRE_ENV` | No | `prod` | Set to `dev` for console log output |

## Documentation

- **Onboard stations:** [docs/operations/onboarding-start-here.md](docs/operations/onboarding-start-here.md) -- the step-by-step guide
- [Deployment quick-start](docs/deployment-quickstart.md) -- set up a fresh deployment
- [v0 scope](docs/v0-scope.md) -- what is built and in what order
- [Architecture](docs/architecture-context.md) -- system design and data flows
- [CI/CD standards](docs/standards/cicd.md) -- Docker topology, deployment, upgrades
- [Security standards](docs/standards/security.md) -- secrets, container hardening
- [Config reference](docs/spec/config-reference.toml) -- all configuration fields
