---
status: READY
created: 2026-12-07
title: Register Nepal Engression for isolated evaluation
---

# Register Nepal Engression for isolated evaluation

Issue [#732](https://github.com/hydrosolutions/SAPPHIRE_flow/issues/732)
implements the local Engression slice of [Nepal model onboarding C3](2026-11-18-nepal-model-onboarding.md#c3--engression).
[#733](https://github.com/hydrosolutions/SAPPHIRE_flow/issues/733) tracks training
onboarding separately.

## Starting point

Main at `600e16094` can configure installed AquaCast entry points from a
private overlay and verify the serving YAML's digest. It has no Engression
entry point. The pinned AquaCast revision already supports coherent Engression
trajectories. A local synthetic run showed 20 members across three daily leads,
checkpoint import and digest binding in memory, and member-based CRPS and rank
histograms. That synthetic run used generated inputs. The owner identified the exact 23
November static-encoder release. Both source export digests match. The pinned
ForecastInterface adapter deserialized its checkpoint and read a daily START
grid at 18:00 UTC with 365 past steps and up to 15 forecast steps. The original
YAML retains 10 paths from 100 draws. The owner chose the unchanged 10-member
output for the isolated evaluation. Set its member minimum to 10 in the
disposable profile.

The orchestrator accepts the independent review for T1. Real evaluation
still requires qualified inputs and reference evidence.

## Local evidence

The approved checkpoint produced all 10 native members at all 15 daily steps
in a forecast and a two-issue hindcast using synthetic inputs. Repeating
the forecast with the same seed produced identical values. The standard
path-and-checksum importer wrote the checkpoint to disposable PostgreSQL.
Readback confirmed the checkpoint and serving digests and zero assignments.
The export records the local fitting split. Complete donor fitting and
preprocessing history remains unverified.

The local handover ends before the proposed November reference window. The
available local weather archive lacks the required 2026 forcing. The
recent-period comparison needs a qualified input and reference export.

## Phase 1 — Register an opt-in model

### T1 — Add the entry point and verify local discovery

- Register `engression_nepal` with the normal AquaCast shim and mark it
  ineligible for alerts. Load it only when the deployment selects that ID and
  supplies its private YAML. Keep packaged CMAL discovery when the section is
  absent and the existing section replacement semantics when it is present.
- Require an Engression head capable of coherent trajectories and explicit
  trajectory retention with a distribution-producing strategy. Reject a
  configured count below the deployment's existing minimum or the FI
  structural floor. Enforce the same count in both full-config and merged
  TOML discovery. Verify the actual count on the real checkpoint before import.
  Preserve native
  member IDs, units, and issue/valid-time semantics through the existing FI
  adapter. Keep the YAML's model/input declarations authoritative. Any upstream
  FI incompatibility goes back to the provider.
- Use a small generated or synthetic test definition and the existing pinned
  AquaCast extra. Verify default exclusion, explicit selection, SHA mismatch,
  and refusal of point, quantile-only and under-floor definitions. Exercise
  both discovery routes with default and non-default floors. Verify native
  trajectories across multiple leads with the pinned runtime. Retain the working
  CMAL and minimal-install paths. Document how to opt in and qualify a bundle.

## Phase 2 — Qualify the real bundle and a recent window

### T2 — Verify the approved checkpoint and serving definition

- Obtain the approved checkpoint, approved inference YAML, independent digests,
  and fitting/preprocessing history. Retain the original training definition
  separately. In a local isolated process, check both digests before loading.
  Use the pinned image/runtime, fixture-safe inputs, and the existing FI
  forecast and hindcast methods. Record member count, timing, units, seeded
  repeatability, missing-input behavior, and resource use.
- Qualify the approved checkpoint with the pinned restricted deserializer
  in a credential-free, network-disabled process. Import by staged path with
  the independent artifact SHA-256 into a disposable database scoped to a
  test group and separate artifact root. The importer promotes within that
  database. Verify artifact identity and serving digest on readback.
  Keep deployment and scheduling changes outside this pilot.

### T3 — Run a bounded recent-period comparison

- Screen Turkeghat's 11–26 November 2026 window as a starting point. Count
  qualified issue times and valid periods per lead against the recorded
  discharge reference and retained weather, including the model's full
  lookback. Verify any real period against fitting and preprocessing records
  before labeling it held out. Treat approved rating-derived references as
  provisional and retain their availability and revision policy.
- Reuse existing hindcast and skill flows in the disposable environment and
  prepare a one-time local analysis on common issue, valid-period, lead and
  reference keys across Engression, SE CMAL and persistence. Compare shared
  median-based scores, report full ensemble CRPS and quantile partial scores
  separately, and keep straddling and complete future periods separate.
  Report exclusions and counts by lead, including insufficient coverage.

```json
{"T1":{"status":"READY","depends_on":[]},"T2":{"status":"DRAFT","depends_on":["T1","approved_bundle"]},"T3":{"status":"DRAFT","depends_on":["T2","qualified_reference_and_forcing"]}}
```
