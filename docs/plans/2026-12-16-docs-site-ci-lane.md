---
status: DRAFT
created: 2026-12-16
title: Reduced CI for pull requests that change only the public docs site
---

# Reduced CI for pull requests that change only the public docs site

**Status:** DRAFT rev 1, 2026-12-16. No plan ID yet (owner grants IDs). HIGH RISK under
`AGENTS.md` (CI integrity and release identity). Owner approved the policy change on
2026-12-16; this plan still needs one independent review before READY. Narrow slice of the
broader [faster CI feedback](faster-ci-feedback.md) plan; it does not depend on it.

## Problem
A pull request that edits only `docs/site/` (static HTML, CSS, JS, images) runs the full
pipeline: unit shards, three integration shards, coverage, image build and scan, and the
AquaCast image proof. That takes about 20 minutes or more and tests nothing the change
can affect. The site is already checked by its own workflow
(`.github/workflows/docs-pages.yml`: links, anchors, duplicate ids, reachability, tag
balance). `docs/standards/cicd.md` currently says no job is skipped for docs-only PRs;
that sentence covers prose files only, and `docs/site/` is not in its allowlist.

## Decision (owner, 2026-12-16)
Allow a reduced CI path for pull requests whose every changed file is under `docs/site/`.
Everything else keeps the full path. Pushes to `main` always run the full path.

## Design
1. **Scope job.** A first job `scope` (PR events only) lists the files changed in both the
   merge-base→head diff and the tested-base→merge diff, NUL-delimited, rename detection
   off, as `release_target.py` does for its docs exemption. It outputs
   `docs_site_only=true` only when both diffs are non-empty and every path starts with
   `docs/site/` and is a regular, non-executable file (mode 100644; no symlinks or
   gitlinks). Any other path, a changed workflow file, an ambiguous merge-base, a fork
   PR, or any error yields `false`. The logic lives in a small stdlib script
   (`tools/ci_scope.py`) with unit tests, not inline YAML.
2. **Gated jobs.** `unit`, `unit-coverage`, `wheel-only-guard`, `integration-shard`,
   `integration`, `build-image-and-scan` and `aquacast-release-image-proof` get
   `needs: scope` and run unless `docs_site_only == 'true'`. A job skipped by `if:`
   reports as skipped, which satisfies required-check names; no check name is removed or
   renamed. The `integration` aggregate keeps its name and passes when its shards are
   skipped by scope.
3. **Kept on every PR:** `lint` (release-target rule, ruff, pyright ratchet, Trivy
   filesystem scan; about 1.5 minutes), `dependency-safety`, and the Documentation Pages
   `prepare` check. Expected wall time for a site-only PR: a few minutes.
4. **`main` and attestation.** `ci-attest` and all heavy jobs run unchanged on pushes to
   `main`, so every commit on `main` still gets a full qualification record. Release
   identity continues to rely on full qualification of the merged commit, not of the PR.
5. **Workflow hash.** Editing `ci.yml` requires refreshing `WORKFLOW_SHA256` in
   `tools/ci_attest.py` (`docs/standards/cicd.md`, "CI action-pin updates"). The same PR
   updates the workflow-inventory and policy tests.
6. **Policy text.** `docs/standards/cicd.md`: replace "No workflow, job, required check
   name or other validation is skipped for docs-only PRs" with the scoped rule above, and
   document the `scope` job in the job table. State plainly that only `docs/site/**`
   qualifies.
7. **Release target.** Unchanged: the current development-phase rule lets such PRs leave
   `RELEASE_TARGET` untouched. When the strict rule returns, a `docs/site/`-only PR needs
   a decision (exempt it in `release_target.py` or bump); record that in the PR.

## Risks and mitigations
- **Misclassification lets code skip tests.** Allowlist by prefix, fail closed, test with
  paths such as `docs/site/../src/x.py`, `docs/sitemap/x`, `docs/site` as a symlink, a
  renamed file leaving `docs/site/`, and a diff that mixes site and non-site files.
- **A site PR that changes the workflow or the check script.** `.github/**` and `tools/**`
  are not under `docs/site/`, so they take the full path.
- **Skipped jobs mistaken for passing tests.** The PR summary shows "reduced CI: docs
  site only" from the `scope` job.
- **Stale heavy results on `main`.** None: `main` always runs the full path.

## Out of scope
Faster full CI, shard rebalancing, branch protection, paid runners, other docs paths
(`docs/*.md` already follows its own allowlist), and any change to the Pages deployment.

## Verification
- Unit tests for `tools/ci_scope.py` covering every case above.
- A throwaway PR changing one `docs/site/` file: heavy jobs skipped, `lint`,
  `dependency-safety` and `prepare` green, total time recorded.
- A throwaway PR changing one `docs/site/` file and one `src/` file: full path runs.
- A push to `main` runs the full path and `ci-attest` passes.

## Open questions for the owner
1. Should `docs/site/` PRs still run the Trivy filesystem scan (kept in `lint`)? Default:
   yes, it is part of `lint` and costs seconds.
2. Is a check name that reads "skipped" acceptable in the PR list, or should the `scope`
   job post an explicit summary line? Default: summary line only.
