---
status: READY
issue: 705
---

# Prepared alert upsert inference

Observation ingestion can fail when PostgreSQL cannot infer the partial unique
index for an alert upsert. Both indexes exist. The active-status predicate is
bound as parameters, which a generic prepared plan cannot prove matches the index.

## Steps

1. Reproduce with custom versus generic prepared plans using PostgreSQL 16,
   psycopg and the existing store in an isolated migrated database.
2. If reproduced, render only the fixed `raised` / `acknowledged` index predicate
   using `sa.literal_column("'raised'")` and
   `sa.literal_column("'acknowledged'")` inside the existing `IN` predicate in
   both station and stationless upserts. All alert values stay
   parameterized; preserve indexes, conflict keys, update fields and transaction
   ownership. No migration or global preparation setting changes.
3. Regression tests cover both scopes with generic prepared execution, repeated
   updates, acknowledged alerts and re-raising after resolution. Run existing alert
   store and observation alert tests, lint and changed-module types.
4. Independent patch review, PR, full CI and owner merge before deployment.

```json
{"steps":[{"id":"reproduce","depends_on":[]},{"id":"fix_and_test","depends_on":["reproduce"]},{"id":"review_and_pr","depends_on":["fix_and_test"]},{"id":"deploy_verify","depends_on":["review_and_pr"]}]}
```

## Operational checks

Inspect ingest transaction boundaries and persisted observation timestamps. Failed
alert writes alone do not prove lost observations. Check archive coverage before
proposing bounded replay. Deployment is separate; verify successful ingest and
assess gaps after rollout. Preserve threshold semantics, local configuration and
external notification behavior. The shared fix applies to every deployment; no
Nepal server access is needed.

Independent Claude plan review completed: no blockers. Regression tests force
`plan_cache_mode=force_generic_plan` and psycopg `prepare_threshold=0` locally.

## Validation

Both forced-generic regression cases failed on the original store with PostgreSQL's
`InvalidColumnReference` and pass with the fixed literals. The focused store and
observation-alert suite passed 29 tests. Independent review reports remain local.

The live BAFU check at 2026-11-30 11:11 UTC found observations from 177 stations
within two hours, latest measurement 10:50 UTC. Production legacy stores use
AUTOCOMMIT and alert evaluation follows observation storage/QC. Thus a failed
alert step does not imply all measurements rolled back; this check is not a full
gap audit. Deployment and post-deployment ingestion verification remain open.
