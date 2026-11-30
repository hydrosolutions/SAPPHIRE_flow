# Bounded stored-skill reads for dashboard first paint

status: READY
owner: Nepal deployment orchestrator
branch: feat/skill-read-breakdowns-20261130
base: a2a70c7b

## Problem and evidence

The existing reviewer `/stations/{id}/skill` read returns every stored stratum.
The observed 630-row example contains 255 overall, 255 summer and 120 winter
rows and transfers approximately 2.5 MB. No flow-regime rows exist in that
example. Source code and contract 3.16 expose only model/artifact selectors.
The frontend needs an overall first read and separate breakdown reads.

A read-only live profile measured 2.688 s in `fetch_latest_scores`, of which
2.246 s was database execution. Filtering overall in SQL still took 2.223 s.
EXPLAIN measured 2.147 s execution, including 2.043 s JIT compilation; a
throwaway connection with JIT disabled read the same 255 rows in 0.108 s.
This does not explain all of the observed 20 s HTTP time: response construction,
transfer size and frontend proxy timing must also be measured. No persistent
host setting was changed. Private evidence belongs outside the repository.

## Proposed contract (not live)

Extend the existing endpoint; do not add a second skill API. Add a parsed enum
query `breakdown=all|overall|season|flow_regime|season_flow_regime`, default `all`.
The response shape and existing artifact selection remain unchanged.
For a fixed station/model/artifact and request time, each non-all response must
exactly equal the corresponding filter of the existing all response. Generation
scope is already artifact-specific (`_scope_match` in `latest_generation_predicate`)
and covers declared-period contexts. Stratum and artifact conditions are outer
WHERE terms only; do not change any generation subquery or its candidate set.
Keep the existing post-selection `eval_period_end <= now` check.

- overall: season IS NULL and flow_regime IS NULL.
- season: season IS NOT NULL and flow_regime IS NULL.
- flow_regime: season IS NULL and flow_regime IS NOT NULL.
- season_flow_regime: both are NOT NULL.
- all: existing behavior.

Apply the selected stratum and requested artifact in SQL before JSONB transfer
and decoding. Preserve the shared latest-generation predicate and context-aware
publication semantics; filtering never selects an older generation. Empty
breakdowns return the existing empty rows shape. No on-demand computation.

Use the existing transaction-local `SET LOCAL jit = off` pattern already used
by observation reads, scoped to the real request transaction for skill reads.
Do not change database/user/pool settings or leak a session setting across
requests. Keep general store callers, including AUTOCOMMIT flow connections,
working unchanged; use the explicit route boundary below.
Do not rewrite generation precedence to improve query cost.

Boundary decision: inject the existing `get_connection` dependency into
`get_station_skill`; after reviewer/station admission and before the service call,
execute `SET LOCAL jit = off` once on that request connection. `get_stores` uses
the same cached `get_connection`, which is a real `engine.begin()` transaction.
Do not add this setting to the shared store or AUTOCOMMIT flow paths. No timeout
setting is copied. Add keyword-only, defaulted breakdown and artifact selectors
to the existing store protocol/implementations/fakes and thread them through
`fetch_station_skill_rows`. All existing store callers retain default behavior.

NULL evidence: `_build_strata` creates `(lead, None, None)` for overall;
`skill_scores` stores nullable season/flow_regime and `_row_to_score` preserves
them. A live `season IS NULL AND flow_regime IS NULL` query returned 255 rows.
The snapshot partitions into 255 overall, 375 season, 0 flow-regime, 0 joint rows.

The frontend discovers artifacts via skill-options, then requests the desired
artifact and breakdown. Existing request defaults remain compatible. Update
the generated API contract version and specialist docs. Metric direction/unit
notes come from existing implemented definitions; no new metric registry API.

## Phases

A. Review plan and boundary choice. No implementation while DRAFT. One independent
Claude plan review under the owner's supplied workflow; resolve findings and
orchestrator readiness before code. Keep review reports private.
Completed: one owner-approved Claude review (US$0.1289569). Resolved the null
encoding and boundary findings with source/live evidence above. Clarified the
row-filter invariant and test partition; rejected the review's unsupported
claim that generation precedence crosses artifacts because the existing
predicate explicitly includes artifact identity. No additional review round.
Orchestrator marks READY after these bounded clarifications.

B. Implement typed selector and SQL pushdown, plus request-local JIT control.
Profile full versus overall response generation, transfer bytes and timings.
If overall remains slow, identify the remaining bottleneck before adding another
schema/projection. Do not promise a one-second network result from a SQL-only test.

C. Behavioral tests and docs. Test all and the four mutually exclusive stratum selections,
their disjoint union equalling all, invalid selectors, unchanged default, explicit and active artifacts, old/current
and partial/empty generations (including a newer complete generation with no
overall rows, which must not revive older overall scores), separate active and
inactive artifact scopes, legacy and declared periods, and schema-1/2
threshold context. Preserve reviewer/station authorization and no-store behavior.
Verify transaction-local JIT reset after commit and error rollback on a one-connection pool, unchanged AUTOCOMMIT behavior, and
no effect on other store consumers. Use existing integration fixtures; no timing
assertions in CI. Run relevant lint/type/contract tests and the full suite after
the final change. Independent patch review, owner-controlled PR merge.

Patch-review correction: tests exposed a pre-existing scalar `/skill` omission
from the shared no-store classifier. Include that exact route in the existing
classifier and verify success/error/redirect/preflight behavior; authorization
and the configured CORS policy are unchanged.

D. Approved deployment and measured API receipt. Test overall first paint and
separate seasons/flow-regime reads with actual stored data. Retain empty-regime
coverage as a legitimate result, not fabricated data. Compare counts/values with
the pre-change all read. Target overall application latency near one second on
the host; report actual external p50/p95 and bytes, not just the target.

## Related operational task

The model-required provisional-input window expansion is a separate operational
DRAFT plan retained with private evidence. It is not a dependency of skill
display and is not implemented by this branch's skill-read patch.

## Out of scope

No new score computation, metric formula changes, invented regime definitions,
training-provenance reinterpretation, rating/datum changes, station promotion,
publication/alert changes, new model or Aquacast change. Metric documentation
must label peak timing in sample steps and sharpness as descriptive conditional
on calibration. Existing historical score references are imported discharge,
not the live provisional input channel.

## Dependencies

```json
{"tasks":[{"id":"A","depends_on":[]},{"id":"B","depends_on":["A"]},{"id":"C","depends_on":["B"]},{"id":"D","depends_on":["C"]}]}
```
