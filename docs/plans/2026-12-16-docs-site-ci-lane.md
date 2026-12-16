---
status: COMPLETE
created: 2026-12-16
title: Reduced CI for pull requests that change only the public docs site
---

# Reduced CI for pull requests that change only the public docs site

**Status:** COMPLETE 2026-12-16: implemented in #826 (scope job and gating), with the page checks in #824. Verified with throwaway PRs (site-only: heavy jobs skipped, all checks in about 1m16s; mixed: full path). The run on `main` after merge (`ci-attest`) was still pending when this was recorded. Plan history: DRAFT rev 2 (round 1 NEEDS CHANGES: one blocker and six findings, all folded). Owner instructed implementation and approved keeping the Trivy filesystem
scan on 2026-12-16; the status stays DRAFT until the orchestrator sets READY. No plan ID yet (owner grants IDs). HIGH RISK under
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
1. **`scope` job, every event.** `scope` runs on `pull_request` and on `push`. On `push` it
   outputs `docs_site_only=false` without computing anything. A heavy job whose `needs`
   include a skipped job is skipped by default, so `scope` must never be skipped:
   otherwise every heavy job, and then `ci-attest`, would skip on `main` and no commit
   there would be qualified (`tools/ci_attest.py` requires every `needs` result to be
   `success`).
2. **Scope logic.** `tools/ci_scope.py`, stdlib only, run as `python3 -I`, with
   `fetch-depth: 0`, `persist-credentials: false`, no `uv sync` and no secrets. It reuses
   the diff derivation in `tools/release_target.py` (`prose_diff` and the tested-base
   logic in `check_pr`) by import, not by copying. It lists both the merge-base→head diff
   and the tested-base→merge diff with
   `git diff --raw -z --no-renames --no-ext-diff --no-textconv --ignore-submodules=none`.
   Output is `true` only when both diffs are non-empty, every status is A, M or D, every
   mode is 100644 and every path starts with the bytes `docs/site/` (trailing slash,
   case-sensitive). Anything else, an ambiguous merge-base or any error outputs `false`.
3. **Gated jobs.** `unit`, `unit-coverage`, `wheel-only-guard`, `integration-shard`,
   `integration`, `build-image-and-scan` and `aquacast-release-image-proof` get
   `needs: scope` and an explicit `needs.scope.outputs.docs_site_only != 'true'`
   condition. `integration` keeps its `always()` and gets
   `always() && needs.scope.outputs.docs_site_only != 'true'`, so it is skipped, not
   failed; its script and name stay unchanged. They do not use `always()` otherwise, so
   they also skip if `scope` itself fails. `ci-attest.needs` is NOT extended with
   `scope` (its expected-needs set in `tools/ci_attest.py` stays as is);
   `MANDATORY_STEPS` gets no `scope` entry because `scope` is not qualification evidence.
4. **Kept on every PR:** `lint` (release-target rule, ruff, pyright ratchet, Trivy
   filesystem scan; about 1.5 minutes), `dependency-safety` (no path filter, untouched),
   and the Documentation Pages `prepare` check. Expected wall time for a site-only PR: a
   few minutes.
5. **`main` and attestation.** On pushes, `scope` is `false`, so every heavy job and
   `ci-attest` run exactly as today. Qualification of the merged commit arrives after
   merge, as it already does for squash merges; a site-only change accepts that.
6. **Workflow hash and tests.** Refresh `WORKFLOW_SHA256` in `tools/ci_attest.py`.
   Update `tests/unit/tools/test_ci_scope.py` (new) and run the tests that load
   `ci.yml`: the workflow-policy and release-identity policy tests,
   `test_ci_credential_absence_guard.py`, `test_trivy_gate_observability.py`,
   `test_ci_version_override.py` and `test_ci_attest.py`.
7. **Policy text (`docs/standards/cicd.md`).** Replace "No workflow, job, required check
   name or other validation is skipped for docs-only PRs" with the scoped rule (only
   `docs/site/**` qualifies; the prose allowlist is unchanged). Add a `scope` row to the
   job table, update the timeout list, the `integration` aggregate row and the
   "CI action-pin updates" note. Add this plan to `docs/plans/README.md`.
8. **Release target.** Unchanged: the current development-phase rule lets such PRs leave
   `RELEASE_TARGET` untouched. When the strict rule returns, `docs/site/` PRs are not in
   the prose allowlist and would need a bump or an explicit exemption; record that in the
   implementation PR.

## Risks and mitigations
- **Misclassification lets code skip tests.** Fail closed. Tests cover: a path that merely
  contains `docs/site` (`docs/sitemap/x`, `src/docs/site/x`), `Docs/site/x` (case), a
  rename or copy out of `docs/site/`, a mode change, a symlink, a submodule, a diff that
  mixes site and non-site files, an empty diff and an ambiguous merge-base.
- **A PR can edit `scope`, `ci_scope.py` or `ci.yml` itself.** A `pull_request` run uses
  the PR's own workflow, so the "workflow changes take the full path" rule is enforced by
  review plus the full run on `main` after merge, not by the PR run. This is no new class
  of exposure (a PR can already edit `ci.yml` to drop jobs). `.github/**`, `tools/**` and
  `ci_scope.py` changes are the reviewer's surface. Never use `pull_request_target`.
- **Required checks and matrix legs.** A matrix job skipped at job level reports one
  unexpanded check name, not the leg names (`unit (scripts)`, `integration (heavy)`). If
  branch protection requires leg names, those would stay "Expected" and block merge. The
  stable aggregate is `integration`. Before implementing, the owner lists the required
  checks from branch protection (not recorded in the repo); the verification below must
  confirm the PR is mergeable, not just green.
- **Skipped jobs mistaken for passing tests.** `scope` writes "reduced CI: docs site
  only" to the step summary.

## Out of scope
Faster full CI, shard rebalancing, branch protection changes, paid runners, other docs
paths (`docs/*.md` follows its own allowlist) and any change to the Pages deployment.

## Verification
- Unit tests for `tools/ci_scope.py` covering every case above.
- A static test that fails if any gated job's `if:` can be false on `push`.
- Throwaway PR changing one `docs/site/` file: heavy jobs skipped, `lint`,
  `dependency-safety` and `prepare` green, PR mergeable under the real required checks,
  total time recorded.
- Throwaway PRs that change (a) one `docs/site/` file plus one `src/` file, (b) only
  `.github/workflows/docs-pages.yml`, (c) only `ci.yml`: each takes the full path.
- A push to `main` runs the full path and `ci-attest` passes.

## Open questions for the owner
1. Which status checks does branch protection require today? (Decides the matrix-leg
   risk above.)
2. ~~Keep the Trivy filesystem scan on site-only PRs?~~ Answered 2026-12-16: yes.
