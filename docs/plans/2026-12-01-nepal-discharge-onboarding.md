---
status: READY
---

# Onboard the missing Nepal discharge histories and calculate skill

## Owner request and verified inputs

The owner requests onboarding discharge for the remaining Nepal stations so that
all available SE CMAL skill can be calculated and served through the API. This is
the immediate priority; forecast channel designation and Burhi operational status
remain separate follow-up work.

Reference main: 411bf0a24 (verified against GitHub on 1 December).
The private November modeller handover contains the original September and October
DHM deliveries. The existing parser successfully validates all 15 missing gauges'
October DFL files, including Burhi (445) and Balephi (620). Source hashes, counts,
date bounds and evaluation overlap are retained outside the repository in the
operator inventory. No restricted values or original files enter Git.

Missing gauges: 225, 280, 350, 404.7, 439.7, 440, 445, 550.05, 602, 602.5,
610, 620, 650, 652, 695. Station 610 ends in 2012; all others overlap 2013–2019.
SE CMAL hindcasts exist for 12 of these gauges in 2013–2019. Generate missing
hindcasts for 280, 445 and 695, and an earlier reference-covered period for 610.
Reuse the other 11 gauges' existing hindcasts after validating their metadata.
Keep scores at the existing six gauges intact unless a scientifically necessary
recomputation is separately identified.

## Smallest supported change

The deployed restricted delivery importer supports exactly six stations and one
delivery identity. Generic observation loading drops restricted-delivery tagging;
it is not a substitute. Migration 0067 explicitly requires a deliberate migration
for a second delivery. Existing observation API filters recognize only September.

1. Introduce the October restricted delivery identity while retaining September's
   constant and semantics. Update all protected observation readers to exclude
   both deliveries whenever existing authorization excludes restricted records.
   Do not broaden observation access while exposing derived skill results.
2. Add an append-only discharge import command using existing DHM parser, typed
   observations, tenant checks, stores and audit. A bounded manifest binds exact
   tenant/network/station code, delivery identity, source path and SHA256. Require
   existing canonical stations; never create/promote stations or modify model
   assignments. Use historical Nepal local-day conversion, MANUAL_IMPORT source
   and the actual October delivery id. Do not manufacture curve links for directly
   delivered Q. Reject collisions with another delivery or changed existing values;
   identical retries are no-ops. Never invoke six-station replacement/deletion.
3. Extend the operator database guard narrowly for October observation inserts
   and scoped QC updates at these 15 existing CHWRR/DHM gauges. Retain September
   behavior, tenant checks, immutable station/delivery identity and truncate denial.
   Do not grant October curve deletion/replacement or station creation. Preserve
   bootstrap verification and role grants. Downgrade refuses retained October rows.
4. Run real configured daily DHM QC, preserving raw inputs and all flags. Do not
   automatically mark delivered values passed or relax QC to increase score counts.
   Use local-day contiguous segments around gaps/offset transitions, as the
   existing delivery QC does. Scope writes to this import. Audit manifest hash,
   row counts, QC outcomes and operator. Missing or incompatible QC configuration
   must be reported before application. Dry run rolls back the real import and QC.
5. Publish via reviewed release after owner merge. Run each station's dry run,
   reconcile exact source hashes/counts/time mapping, then apply using the scoped
   operator role. Existing six-gauge observations and all water levels remain intact.
6. Reuse existing hindcast/scoring flows. Check forcing/model history and choose
   supported windows for the four missing/misaligned hindcast scopes. Retain run,
   artifact, forcing, training exposure and period metadata. Compute complete skill
   generations using QC-passed historical Q for all applicable metrics, leads,
   seasons/regimes and diagrams. Preserve undefined/unsupported results as such.
   Verify scalar/options/diagram API counts against persisted generations, with
   a 21-gauge completion report and explicit residual gaps.

Historical imported discharge does not certify current provisional discharge or
future forecasts. No provisional-to-measured conversion is needed for this task.

## Verification and sequencing

### Review resolution and readiness

One independent Claude review completed (US$0.339), with no blockers and four
major findings. The owner explicitly delegated coordination and implementation
on 1 December. Orchestrator marks READY with the following implementation details:

- Centralize restricted delivery IDs as an immutable set. Update collection-based
  exclusion in reader contracts and every observation API surface; preserve NULL
  delivery visibility, existing admin exceptions and unconditional Swiss exclusions.
  Behavioral tests cover both deliveries, ordinary rows and authorized access.
- Use `compute_skills_flow` directly; do not invoke six-station target qualification
  or its September-only observation reader. Import tests assert station/target and
  assignment preservation. Verify existing group scope before new hindcast runs.
- Replace only the existing guard function body, retaining SECURITY INVOKER,
  pinned search path, triggers and WHEN clauses. Hardcode October's exact 15 codes,
  DHM network and CHWRR tenant; permit only observation INSERT/QC UPDATE. Compare
  the entire OLD/NEW record excluding QC status/flags/version on October UPDATE.
  Keep all other October table operations denied. Downgrade checks before mutation.
- Serialize each station import, pre-read natural keys and reject cross-delivery or
  changed values/provenance. Insert only absent keys and reconcile exact stored
  rows. Database immutability protects against a concurrent overwrite. Identical
  retries retain QC and audit only actual new work.
- Reuse configured daily QC and station overrides without inventing new ceilings.
  The live configuration has generic daily DHM rules but only six station-specific
  ceilings. Report this limitation explicitly; basic configured QC is not scientific
  validation. Do not impose an unconfigured ceiling or falsely claim discriminating
  rate/baseline checks. Keep unchecked/suspect/failed observations out of scoring.
  Evaluate contiguous local-day segments and update only exact October rows with
  the current discharge QC version. Disclose skipped checks in results.
- Source paths remain outside checkout; validate string station codes, file hashes,
  headers and duplicate scope before writes. No curve links are inferred. Per-station
  real-transaction dry runs keep locks bounded and emit aggregate reports before
  rollback. Record source hashes and actual delivery identity in audit.
- Inspect forcing coverage for station610 before choosing its window. Final report
  maps station/run/period/qualified overlap/generation and API scalar/diagram counts;
  verify diagrams retain aggregate-only restricted-data behavior.

One independent Claude plan review; resolve findings, then designated orchestrator
sets READY. Implementer does not execute DRAFT. One independent Claude patch review.
Check source/header/hash mismatches, duplicate/cross-delivery collisions, retry
idempotence, old delivery preservation, historical time-zone transition, real QC
exclusions, cross-tenant/code guard denials, restricted reader isolation, migration
upgrade/downgrade and bootstrap compatibility. Run focused tests, lint/types and
the full suite after the final code change before merge. Hold PR for owner merge;
do not hot-patch containers or use owner credentials for ordinary import.

Live execution must preserve operational forecast/ingest capacity; bounded imports
and hindcast batches, one scoring writer per scope. Keep raw evidence and full
review reports private. Store only aggregate results and concise review outcomes
in repository documentation.

```json
{"phases":[{"id":"review","depends_on":[]},{"id":"implement","depends_on":["review"]},{"id":"verify","depends_on":["implement"]},{"id":"release","depends_on":["verify"],"gate":"owner merge and staging authority"},{"id":"import_and_score","depends_on":["release"]}]}
```
