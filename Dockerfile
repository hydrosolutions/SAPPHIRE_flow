# Official Python 3.14.11 maintenance image; manifest-list pin verified 2026-12-09.
FROM python:3.14.11-slim@sha256:4f5e968fa5626f4e8cd05b669f930d985d25643c98017d71e4a013f42c5debe0 AS builder

# ghcr.io/astral-sh/uv:0.11.7 (manifest-list digest pinned 2026-04-21 per Plan 064 B5)
COPY --from=ghcr.io/astral-sh/uv:0.11.7@sha256:240fb85ab0f263ef12f492d8476aa3a2e4e1e333f7d67fbdd923d00a506a516a /uv /usr/local/bin/uv

WORKDIR /app

# Build tooling for sdist-only deps on linux/arm64 (exactextract publishes no
# linux/aarch64 wheel; see Plan 056 D3). Builder stage only — the final image
# copies .venv and excludes these packages.
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential cmake git libgeos-dev \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml setup.py uv.lock README.md ./

# recap-dg-client (Plan 082 Task 2H) is a private git dependency
# (hydrosolutions/recap-dg-client) with no published wheel — `uv sync`
# clones it, so the builder needs authenticated HTTPS git access. Build with:
#   docker build --secret id=recap_dg_client_token,env=RECAP_DG_CLIENT_TOKEN .
# The secret is mounted only for this RUN's environment; the git credential
# rewrite is written to /root/.gitconfig and removed again inside the SAME
# RUN so the token never lands in a committed image layer. Removal trigger:
# once recap-dg-client publishes to the hydrosolutions private package
# index and this can install as a wheel with no source build, drop this
# step (IT-specialist Plan 080-style follow-up).
# aquacast (Plan 159 D17/T2) is the SECOND private git dependency. It is an
# OPTIONAL extra: only the forecast-cycle worker image installs it, because it
# pulls torch and the whole ML stack. Pass `--build-arg WITH_AQUACAST=1` plus the
# secret to build that variant:
#   docker build --build-arg WITH_AQUACAST=1 \
#     --secret id=recap_dg_client_token,env=RECAP_DG_CLIENT_TOKEN \
#     --secret id=aquacast_token,env=AQUACAST_TOKEN .
# Without the arg the extra is skipped and no aquacast token is needed at all,
# which is what the default/ingest images want.
ARG WITH_AQUACAST=0

RUN --mount=type=secret,id=recap_dg_client_token \
    --mount=type=secret,id=aquacast_token,required=false \
    git config --global url."https://x-access-token:$(cat /run/secrets/recap_dg_client_token)@github.com/hydrosolutions/recap-dg-client.git".insteadOf "https://github.com/hydrosolutions/recap-dg-client.git" \
    && if [ "$WITH_AQUACAST" = "1" ]; then \
         git config --global url."https://x-access-token:$(cat /run/secrets/aquacast_token)@github.com/hydrosolutions/aquacast.git".insteadOf "https://github.com/hydrosolutions/aquacast.git" \
         && uv sync --frozen --no-dev --no-install-project --extra aquacast; \
       else \
         uv sync --frozen --no-dev --no-install-project; \
       fi \
    && rm -f /root/.gitconfig

ARG SAPPHIRE_RELEASE_VERSION
ARG SAPPHIRE_SOURCE_REVISION
COPY src/ src/
COPY alembic.ini ./
COPY alembic/ alembic/
RUN test -n "$SAPPHIRE_RELEASE_VERSION" \
    && test -n "$SAPPHIRE_SOURCE_REVISION" \
    && if [ "$WITH_AQUACAST" = "1" ]; then \
         SETUPTOOLS_SCM_PRETEND_VERSION_FOR_SAPPHIRE_FLOW="$SAPPHIRE_RELEASE_VERSION" \
           uv sync --frozen --no-dev --no-editable --extra aquacast \
         && .venv/bin/python -c "import aquacast, torch; from sapphire_flow.models.aquacast import AquacastShim, CmalPoolPT, CmalSmall; assert issubclass(CmalPoolPT, AquacastShim); assert issubclass(CmalSmall, AquacastShim)"; \
       else \
         SETUPTOOLS_SCM_PRETEND_VERSION_FOR_SAPPHIRE_FLOW="$SAPPHIRE_RELEASE_VERSION" \
           uv sync --frozen --no-dev --no-editable; \
       fi


# Official Python 3.14.11 maintenance image; manifest-list pin verified 2026-12-09.
FROM python:3.14.11-slim@sha256:4f5e968fa5626f4e8cd05b669f930d985d25643c98017d71e4a013f42c5debe0

ARG SAPPHIRE_RELEASE_VERSION
ARG SAPPHIRE_SOURCE_REVISION
LABEL org.opencontainers.image.version="$SAPPHIRE_RELEASE_VERSION" \
      org.opencontainers.image.revision="$SAPPHIRE_SOURCE_REVISION"

RUN groupadd -g 1000 app && useradd -u 1000 -g 1000 -m app

# Add the PostgreSQL Global Development Group (PGDG) apt source + GPG key for versioned client packages.
# Debian's default repo ships postgresql-client-15, which can't dump a postgres 16 server.
# PGDG apt signing key, vendored 2026-04-21. Fingerprint: B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8.
# Source key id ACCC4CF8 (PostgreSQL Debian Repository). Rotate deliberately per Plan 064 B6 / D11.
COPY docker/keys/apt.postgresql.org.asc /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates gnupg curl \
    && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt $(. /etc/os-release; echo $VERSION_CODENAME)-pgdg main" \
       > /etc/apt/sources.list.d/pgdg.list \
    && rm -rf /var/lib/apt/lists/*

RUN apt-get update && apt-get install -y --no-install-recommends \
      gosu curl postgresql-client-16 libexpat1 libgeos-c1v5 libeccodes0 \
    && rm -rf /var/lib/apt/lists/*

# Apply available package upgrades on top of the pinned base. The base digest is
# pinned deliberately for reproducibility, which means it lags trixie-security by
# however long the upstream python image takes to rebuild — and CI's Trivy gate
# then fails on a fixable HIGH/CRITICAL until it catches up.
#
# Concretely (2026-08-17): CVE-2026-53615 in util-linux/bsdutils. The base still
# ships 2.41-5; trixie-security has 2.41.5-0+deb13u1. Re-pinning the base does
# NOT help — the current `python:3.14-slim` carries the same unpatched version.
#
# WHAT THIS ACTUALLY DOES, precisely — an earlier version of this comment claimed
# "security-only", which is false and is corrected here:
#   * It upgrades already-installed packages from EVERY configured feed — Debian
#     main, trixie-security, AND the PGDG repo added above — not security alone.
#     An earlier draft restricted the source list; that was dropped as fragile,
#     and this comment failed to follow.
#   * `upgrade` (not `dist-upgrade`) will NOT add or remove packages. The
#     corollary is that it silently LEAVES A PACKAGE UNCHANGED when its fix needs
#     another package's install status to change — so it does not absorb every
#     fixable finding, and Trivy remains the backstop that catches the remainder.
#   * It therefore INCREASES build drift rather than preserving reproducibility:
#     two builds of the same digest at different times can differ. That is the
#     accepted live-OS-feed residual risk already recorded in
#     `docs/standards/security.md` § Accepted residual risk, widened slightly.
#
# Scope of the CI symptom, also corrected: CI runs on pushes to `main` and on
# pull-request events, so a new advisory does not retroactively flip completed
# checks — it fails the NEXT run of each.
RUN apt-get update \
    && apt-get upgrade -y \
    && rm -rf /var/lib/apt/lists/*
# libexpat1: runtime dependency of rasterio's binary extensions (via rioxarray in the
# gridded-NWP extractor). Added 2026-04-19 as an A3 step-8 finding.
# libgeos-c1v5: provides libgeos_c.so.1 required by exactextract (used by
# ExactExtractGridExtractor for basin-average extraction from NWP grids).
# libeccodes0: ecCodes C library that cfgrib / xarray use to parse GRIB2
# files from MeteoSwiss ICON-CH2-EPS. The Python eccodes wheel is a thin
# ctypes wrapper; the system shared library must be present at runtime.
# Added 2026-04-23 after Sprint 1.3 forecast-cycle live run surfaced
# "Cannot find the ecCodes library" from cfgrib.

# Install dependencies in the builder, not in running containers. The base's
# unused pip vendors vulnerable libraries; remove its code and bootstrapper too,
# not just scanner metadata. Keep the application venv and builder unchanged.
RUN rm -rf /usr/local/lib/python3.14/site-packages/pip \
        /usr/local/lib/python3.14/site-packages/pip-*.dist-info \
        /usr/local/lib/python3.14/ensurepip \
        /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.14 \
    && /usr/local/bin/python -I -c "import importlib.util; from pathlib import Path; \
        assert all(importlib.util.find_spec(name) is None for name in ('pip', 'ensurepip')); \
        assert not list(Path('/usr/local/bin').glob('pip*')); \
        assert not list(Path('/usr/local/lib/python3.14/site-packages').glob('pip*')); \
        assert not Path('/usr/local/lib/python3.14/ensurepip').exists()"

WORKDIR /app

COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

# Plan 147 Slice D: idempotent least-privilege DB role bootstrap, run by the
# `init` service (docker-compose.yml) after `alembic upgrade head`. `init`'s
# CMD runs as the non-root `app` user (entrypoint.sh's `gosu app`), so these
# need explicit app ownership + execute bit — not just root-readable.
COPY --chown=app:app docker/bootstrap-roles.sh docker/bootstrap-roles.sql /app/docker/
RUN chmod 755 /app/docker/bootstrap-roles.sh

COPY --from=builder --chown=app:app /app/.venv /app/.venv
COPY --from=builder --chown=app:app /app/src /app/src
COPY --from=builder --chown=app:app /app/alembic.ini /app/alembic.ini
COPY --from=builder --chown=app:app /app/alembic /app/alembic

# Plan 218: curated operator scripts an operator runs AGAINST a deployment
# (not the whole scripts/ directory — see docs/plans/218-ship-operator-scripts-in-the-image.md
# D1/D2 for what's excluded and why). `docker exec`/`compose exec` bypasses
# this image's ENTRYPOINT (docker/entrypoint.sh), which is where DATABASE_URL
# is assembled from DATABASE_URL_TEMPLATE and where the process drops from
# root to `gosu app` — every one of these scripts requires DATABASE_URL and
# will exit before doing anything real without it. Invoke through the
# entrypoint explicitly, e.g.:
#   docker compose exec -T <service> /entrypoint.sh python /app/scripts/onboard.py --help
COPY --chown=app:app \
    scripts/import_caravan_attributes.py \
    scripts/onboard.py \
    scripts/backfill_meteoswiss_history.py \
    scripts/backfill_era5_land_history.py \
    scripts/validate_forcing_reference.py \
    scripts/create_station_group.py \
    /app/scripts/

ENV PATH="/app/.venv/bin:$PATH"

ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "-m", "sapphire_flow"]
