---
status: READY
owner: orchestrator
---

# Recover bounded history for explicitly mapped onboarding stations

Orchestrator readiness: independent Claude review completed; its scope-narrowing,
admission and QC-accounting findings are incorporated below. Provider identities
are already typed integer IDs; no new normalization scheme is introduced.

Historical ingest currently admits only operational/gauged stations. Live ingest
already permits explicitly mapped onboarding stations to retain raw water levels.
Extend the historical path to reuse that exact capture policy, so new stations can
recover provider history without pretending to be operational or QC-passed.

Keep tenant-scoped writer identity, unique provider mapping, explicit UTC bounds
(maximum 31 days), existing pagination/byte/request limits, a newer stored cursor,
and rejection of overlapping enabled legacy custody. Reject paused stations and
suspended/decommissioned or otherwise unadmitted stations before HTTP. No caller
dependency injection or global-admin path is added.

For each requested onboarding station (status ONBOARDING), first validate tenant
and reject ingest_paused. Call onboarding_capture_scopes using a dataclasses.replace
copy of DhmConfig containing only its exact source binding, and all of its rating
bindings regardless of admission. Validate provider-ID uniqueness against the
original complete config before narrowing it; provider IDs are parsed integers.
Require exactly one returned scope matching station, tenant and canonical provider.
Other non-judged statuses remain refused. Unrelated onboarding mappings do not
participate in this scoped helper call. The helper preserves explicit onboarding
UUID, unknown reference and rating-admission compatibility checks. Reject missing
or ambiguous opt-in rather than infer a mapping. Operational stations keep their
existing path. Apply restrict_onboarding_rows before capture dispatch, retain RAW
rows, and exclude onboarding IDs from recovery scopes, the QC station loop, its
network map, threshold requested_keys and native_capture_backlog. RAW onboarding
captures do not count as a permanently pending ordinary-QC backlog.
No derived discharge, forecast, alert, station status or configuration is changed
by historical capture. Existing bounded rating reconciliation remains a separate
operation after capture, with provenance and rejection reasons retained.

Tests: explicit onboarding history accepted and remains raw; ordinary historical
QC preserved; unmapped/mismatched/paused/foreign/suspended stations denied before
network; mixed operational/onboarding request isolates QC and backlog; non-water-level response
refused; existing bounds/cursor/alias/legacy-custody protections unchanged.
Update operations and touchpoint docs. Independent Claude plan review precedes
READY and code; independent patch review and full CI precede owner merge.

```json
{"nodes":["review","implement","verify","owner_merge","bounded_recovery"],"edges":[["review","implement"],["implement","verify"],["verify","owner_merge"],["owner_merge","bounded_recovery"]]}
```

Deployment is separate from PR717 historical native-discharge import. Begin stage
recovery with one seven-day interval, verify capture/QC/reconciliation outcomes,
then bounded station/month batches up to the actual model lookback. Do not claim
full provider coverage from one successful window or relabel retrospective data
as available to forecasts issued before capture.

Independent Claude plan review identified scope narrowing and QC accounting
requirements; clarified above. Existing live dispatch validates captured identity
and preserves capture-time availability/idempotency. Preserve those contracts;
test actual historical dispatch, including missing outcomes and out-of-window
responses under the adapter existing bounded-window contract. A station without
a newer live cursor still cannot use this historical path. Explicit provisional
rating evaluation may consume admitted RAW captures with warnings; do not claim
RAW is categorically unusable or bypass its exact rating-reference opt-in.
