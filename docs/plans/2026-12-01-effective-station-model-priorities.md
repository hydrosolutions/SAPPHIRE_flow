---
status: READY
owner: orchestrator
---

# Expose group model priorities in station detail

Independent Claude review completed with no blockers. The orchestrator incorporated
its compatibility, failure-contract and ordering findings before setting READY.

## Problem and outcome

Nepal SE CMAL is assigned through a station group at priority 50. Persistence and
climatology have station assignments at 90 and 100. Station detail exposes only
the latter, so the map ranks climatology ahead of the unlisted SE model. Lower
priority numbers rank first. Reuse the existing response fields and priority
configuration; do not add a second primary-model designation. Runtime station and
group dispatch remain separate (run_forecast_cycle); neither row overrides the
other in this read-only inventory. No source discriminator is added to the wire.

## Scope

Extend GET station detail's model_assignments with assignments from groups that
contain this station and belong to its tenant. Preserve all existing station rows,
including inactive rows, and all group statuses/cadences/priorities. Multiple rows
for the same model are intentional: the existing dashboard selects the minimum
active priority, preserving inactive and different-cadence information. Sort the
combined response by (priority, model id, cadence seconds, status value); exact
ties have identical wire fields. Document that existing station rows now sort.
Reject inconsistent group/assignment identities; never disclose another tenant's
group metadata. Wrong tenant, absent membership or mismatched assignment group id
returns generic 503 without group identifiers. Authenticate and scope the station
before reading memberships. Existing production/fake stores both have group_store;
accept its per-group reads for this bounded station-detail endpoint.
Use existing group_store reads and response conversion; no migration, scheduling,
model execution, priority mutation or forecast publication change.

## Phases

1. Independent Claude plan review; orchestrator resolves findings and sets READY.
2. Add the group-assignment projection, API behavior tests and contract/touchpoint
   documentation. Tests cover group-only station, mixed station/group priorities,
   inactive rows, duplicate model cadences, and foreign-tenant metadata refusal.
3. Independent patch review; resolve findings. Run targeted tests, lint and type
   checks; full default suite in CI after final change. Open PR for owner merge.
4. After merge/release, deploy and verify real Nepal station metadata and map
   selection. Separately configure current SE with a unique numerically lowest priority,
   preserving persistence 90 and climatology 100; retain a before/after receipt.

```json
{"nodes":["review","implement","verify_and_review","owner_merge","deploy"],"edges":[["review","implement"],["implement","verify_and_review"],["verify_and_review","owner_merge"],["owner_merge","deploy"]]}
```

## Related work and boundaries

Historical discharge importer PR717 is merged and awaiting canonical release;
its deployment/import/skill execution is independent. Observation history recovery
and station-model provisional persistence need separate bounded implementation
passes. This change does not claim those inputs or forecasts already exist.
