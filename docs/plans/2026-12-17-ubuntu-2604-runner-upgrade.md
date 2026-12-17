# Move CI and delivery from Ubuntu 24.04 to 26.04 on purpose

status: DRAFT

## Problem

`ubuntu-latest` now resolves to Ubuntu 26.04 on some runs. Two things broke on it
and are pinned to `ubuntu-24.04` today:

- Nightly integration (`integration-nightly.yml`): `apt-get install libeccodes0
  libexpat1 libgeos-c1v5` fails on 26.04 with a libevent version conflict
  (eccodes pulls eckit and openmpi, openmpi needs a libevent build the mirror
  does not offer for that image). Every nightly failed from 2026-12-10 until
  the pin, before any test ran, so a week of nightly integration is unknown.
- Staging delivery (`2026-11-19-staging-runner-pin.md`): the exporter guard
  requires Docker 28.0.4, 26.04 ships Docker 29.4.2.

Already pinned to 24.04 in `ci.yml`: `scope`, `unit`, `integration-shard`.
Still on `ubuntu-latest`: `lint`, `unit-coverage`, `wheel-only-guard`,
`integration` (aggregate), `build-image-and-scan`, `aquacast-release-image-proof`,
`ci-attest`, the LINDAS weekly jobs, `dependency-safety`. They do not install
eccodes, but they will change underneath us when GitHub finishes the switch.

## Goal

Choose the moment of the move, not GitHub. Leave 24.04 only when the
eccodes/geos install, the Docker guard and the full CI are proven on 26.04.

## Tasks

1. **Reproduce and classify** (no repo change): a throwaway `workflow_dispatch`
   run (or a fork run) on `ubuntu-26.04` that runs only the apt step and prints
   `apt-cache policy` for the libevent, openmpi, eckit and eccodes packages.
   Record whether the conflict is a stale mirror (transient) or a real archive
   gap. Look at whether Ubuntu 26.04 ships a newer eccodes that avoids openmpi.
2. **Decide the route**: wait for the archive, install eccodes another way (a
   wheel that bundles it, or the project's own base image), or stay on 24.04 until
   its end of standard support.
3. **Re-qualify delivery**: the exporter guard's Docker version policy for 29.x,
   with the same per-run smoke as the 2026-11-19 plan.
4. **Flip pins one job group at a time**: first the nightly (it is the canary,
   nothing merges on it), then `ci.yml` jobs, then delivery. Update the tests that
   assert the runner label (`tests/unit/tooling/test_ci_capacity_preparation.py`,
   `tests/unit/tools/test_private_verification.py`).
5. **Pin the remaining `ubuntu-latest` jobs to an explicit version** until the
   move, so GitHub's rollout cannot change them silently.

## Out of scope

Dockerfile base images and the deployed containers (separate from the runner OS).

## Exit

Nightly green on 26.04 for 7 nights, then CI and delivery moved, each in its own PR.
