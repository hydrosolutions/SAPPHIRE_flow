---
status: READY
---

# Forecast evaluation before ordinary station promotion

The owner wants explicitly approved stations to receive provisional forecasts
while their datum and installation continuity remain unverified. Ordinary
promotion currently refuses these stations, and forecast selection only accepts
operational stations. Do not invent metadata or weaken ordinary promotion.

## Scope and decisions

1. Extend the existing provisional-rating binding with a default-off admission
   enum: `station_admission = "operational_only"` (default) or
   `"onboarding_evaluation"`. The latter requires native capture evidence. Keep
   organization, provider IDs, approval files and real station mappings private.
2. A shared admission helper checks the exact tenant/station/code/network,
   river kind, measured metre water levels, native capture opt-in and matching
   provider identity. Use the existing owner-assumed immutable reference evidence
   and model allow-list. Unknown/mismatched identities fail closed; suspended and
   decommissioned stations are never admitted. No status or target DB writes.
3. In a `provisional_rating` forecast cycle only, include admitted onboarding
   stations, and restrict them to the binding's station/model pairs for both
   selected-weather and ordinary group dispatch, before the empty-station
   return. The provisional cycle already skips station-level dispatch; retain
   that exclusion explicitly and test it. Existing assignment, artifact,
   basin, weather, statics, FI input gates and QC remain authoritative. Standard
   cycles remain operational-only. No change to model code or FI contracts.
4. Permit the raw-onboarding capture opt-in to coexist with a rating binding
   only for an explicitly admitted onboarding station. Retain the existing raw
   capture path: no normal QC/derived-discharge/observation-alert admission, no
   second fetch or capture, and no cursor or request-budget change. Existing
   bounded native reconciliation consumes retained captures and marks unassessed
   QC honestly. Onboarding stays excluded from native QC recovery and native
   dispatch; the raw-onboarding writer is the sole capture writer. Recurring
   reconciliation excludes inactive onboarding-evaluation bindings. The store
   also validates lifecycle/admission for direct or explicit backfill calls.
   Ingest pause still wins for polling. Ordinary promotion retains the existing
   handoff requirement to remove the raw opt-in.
5. For onboarding stations, persist only genuine `provisional_rating` outputs
   and provisional rejections with rating lineage. Withhold weather-only or
   measured-only standard-purpose results/rejections, with an explicit error
   reason in the cycle result. Never fabricate lineage. Existing operational
   stations retain their current mixed-output semantics. No publication,
   alerts or standard model state from this evaluation cycle. Stale/empty
   history can therefore leave an activated station without a forecast.
6. Activation uses private complete overlays, retaining existing bindings and
   declared time grids. Record owner approval and exact latest delivered curve
   snapshots. Test a bounded run and API read-back before claiming success;
   stale feeds and refused model inputs remain visible. Remove the opt-in to
   roll back, without deleting observations or forecasts.

## Implementation and tests

- Config/domain admission enum; shared helper; forecast station selection and
  pair restriction; raw capture overlap admission; affected docs.
- Tests: default denial, exact approved admission, wrong tenant/code/provider,
  duplicate binding, legacy evidence refusal, suspended/decommissioned denial,
  unapproved models, standard-cycle exclusion, raw capture exactly once,
  retry/empty/stale feed retention, pause preservation, no ordinary QC/alerts,
  retained rating warnings and actual provisional group dispatch.
- Include onboarding-only and mixed-lifecycle groups; no standard forecasts,
  standard rejections or state for admitted onboarding stations. Suspended or
  decommissioned evaluation bindings are skipped; operational plus retained
  raw opt-in still refuses the ordinary handoff.
- Run focused config/ingest/native-cycle tests, lint and changed-module typing.
  Full suite must pass in CI before the owner merges. No release or host code
  patch before that reviewed merge.

## Phases

```json
{"phases":[{"id":"review","depends_on":[]},{"id":"implement","depends_on":["review"]},{"id":"validate_and_patch_review","depends_on":["implement"]},{"id":"owner_merge","depends_on":["validate_and_patch_review"]},{"id":"deploy_and_activate","depends_on":["owner_merge"]}]}
```

## Boundaries

No new schema, alternative forecast store, synthetic datum, silent standard
promotion, re-training, modified ratings, extrapolation-policy changes, or
unbounded history downloads. Operational-only stations and configurations keep
their existing behavior. Raw capture remains independently reversible.

Independent Claude review completed 30 November (US$0.131). The orchestrator
accepted the standard-purpose isolation, pair-scoping and lifecycle findings
and incorporated their resolutions above. The recovery finding partly
misread the existing flow: reconciliation already receives all configured
bindings, independently of native capture/QC dispatch. Preserve that split,
add explicit inactive filtering and verify it rather than admitting raw
onboarding observations to ordinary QC. Full review remains private.

Independent patch review found one exception-path isolation gap. Normal and
exceptional group rejections now share the same admission check; the regression
verifies both routes preserve operational rejections while withholding ordinary
rejections for onboarding stations. Full review reports remain private.
