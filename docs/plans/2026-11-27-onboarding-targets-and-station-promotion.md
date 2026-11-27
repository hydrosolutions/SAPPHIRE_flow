---
status: DRAFT
created: 2026-11-27
owner: station-onboarding agent
parent: 2026-11-27-small-deployment-validation.md
related: 540-general-station-onboarding-tools.md
---

# Declare station targets while onboarding; promote station-scoped, weather-free models

Base: `origin/main` `90ad22d40`. One PR, MVP scope (hardening deferred).

## Why

The deployment agent's small-model walkthrough (evidence under
`/private/tmp/sapphire-small-model-v2-20261127/`, synthetic tenant, real worker)
stopped at two supported-route gaps. Both were re-verified by reading `main`.

1. **No command declares forecast targets.** `create_station` writes
   `forecast_targets=None` (Plan 540 M2 fixed value). Model onboarding's
   `validate_compatibility_for_unit` then reports every target as missing and the
   unit ends `skipped_compat` (flow state `Completed`, zero artifacts). The docs
   say "declare station forecast targets … before training"
   (`docs/operations/model-onboarding.md`), but the only writer is
   `promote_station`, which needs an ACTIVE assignment, which needs training.
   The command-first route is a cycle.
2. **Promotion sees only group assignments and demands weather.**
   `station_promotion._active_models` reads group assignments only, but a
   station unit produces a STATION assignment. Condition 5 always demands active
   bindings for every weather role plus `--weather-scope`, although a model such
   as `linear_regression_daily` declares no weather features.

The missing basin in the walkthrough is a genuine, separate prerequisite (existing
basin importer) and is not part of this plan.

## Decisions (owner, 2026-11-27)

- A **separate command** declares targets (not an option on `create_station`),
  so existing stations are served too.
- Plan first, fresh worktree/branch (`docs/onboarding-targets-station-promotion`).

## Scope

### T1 - `declare_station_targets` command

`python -m sapphire_flow.cli.declare_station_targets --tenant T --network N
--code C --target discharge|water_level --operator O [--apply]`.
**Exactly one target** (review finding 3): promotion writes a single target, and
training/hindcast choose the observation parameter with `next(iter(targets))`,
which is hash-order dependent for a set of two.

- Dry run by default; `--apply` writes. Same conventions as `create_station` and
  `promote_station`: `--config`/`SAPPHIRE_CONFIG`, `resolve_run_principal`,
  `enforce_tenant_isolation` (refusal audit row on mismatch), exit codes
  0 ok / 2 usage / 3 refused. The `TenantIsolationError` is caught INSIDE the
  `engine.begin()` block, as `promote_station` does, so the refusal row commits.
- Refuse unless the station is ONBOARDING. An OPERATIONAL station's targets are
  not editable here (changing live forecasting is out of scope).
- The target must be one of the station's `measured_parameters` and one of the
  values `promote_station --target` accepts.
- Writes `forecast_targets` only. Never changes status. One audit row (new
  `AuditEventType.STATION_TARGETS_DECLARED`; the column is plain text, so no
  migration, following Plan 540's note on the audit types) with the operator,
  previous and new targets.
- Idempotent: identical targets print NO CHANGE and write nothing.
- No `promotion_allowed` gate: declaring targets does not start forecasting
  (forecast cycle selects OPERATIONAL stations). Promotion keeps its host switch.

### T2 - Promotion reads station-scoped assignments

`_active_models` takes the union of ACTIVE station assignments
(`fetch_model_assignments`) and ACTIVE group assignments, the same union
`basin_importer` already uses. INACTIVE assignments stay excluded. Condition 4 additionally requires at least
one active model outside `FALLBACK_MODEL_IDS` (`types/ids.py`): CAMELS-CH-style
onboarding gives every station ACTIVE fallback assignments (persistence,
climatology), which are weather-free, so without this a fallback-only station
would promote with no real model (review finding 2). Condition 4's
text and `check_group_and_model` wording say "assignment", not "group", where
the station route applies. The readiness report's `check_group_and_model` gets the same union in this PR
(about five lines; otherwise the readiness CLI contradicts a passing promotion
dry run).

### T3 - Weather condition follows the model

Condition 5 is relaxed only when the active model set is non-empty, every model
is installed, and none declares past or future dynamic weather features (an empty
set is not vacuously weather-free). In that case the `--weather-scope`/polygon
naming check and the REANALYSIS/OPERATIONAL role requirements are dropped, but
**exactly one FORECAST-role binding is still required**: the forecast cycle calls
`fetch_forecast_binding` for every OPERATIONAL station and counts a station
without one as failed (review finding 1, verified in
`run_forecast_cycle.py` and `station_store.py`). If any active model needs
weather, behaviour is exactly as today. Derived from the model's
`data_requirements`, not from a new station flag. An uninstalled model is
already a failing statics/lookback condition and keeps failing; for weather it
is treated as needing weather (fail closed).

### T4 - Promotion and declared targets agree

If targets were declared, `promote_station --target` must be one of them,
otherwise REFUSED with the reason. With none declared it behaves as today.

## Not changed

Basin, datum, statics and lookback conditions; `promotion_allowed`; tenant
isolation; skill gates; weather/group-model behaviour; model and FI math;
deployment registration. Targets declared or training succeeding never
activates a station; activation stays the separate `promote_station --apply`.

## Tests (contracts)

- T1: dry run writes nothing; apply writes targets and one audit row, status
  stays ONBOARDING; refuses OPERATIONAL, unmeasured parameter, empty set, wrong
  tenant (refusal audit); repeat is NO CHANGE.
- T2: station-assigned ACTIVE model satisfies condition 4; INACTIVE does not;
  group assignment still does; both present yields the sorted union.
- T3: no-weather model promotes with no bindings or scope; a model with weather
  features still fails without bindings/scope; uninstalled model fails closed.
- T4: `--target` outside declared targets is REFUSED; inside passes.
- Integration (testcontainer Postgres, as `test_promote_station_pg.py`): declare
  -> station-scoped assignment -> dry-run promotion, with a synthetic basin.
- T2: a station whose only ACTIVE assignments are fallbacks is REFUSED.
- T3: empty model set is not N/A; a weather-free model with no FORECAST binding
  still fails condition 5.
- Walkthrough acceptance (deployment agent reruns after merge): declared target,
  normal worker run produces the station artifact and assignment, promotion
  dry run passes everything except what is truly absent (basin until imported),
  and, on the synthetic tenant, one real forecast cycle produces a forecast for
  the promoted station. UNVERIFIED by review: the per-track Gateway path for a
  weather-free station with no polygon; the acceptance cycle settles it. If it
  fails, that is cycle work and a separate plan.
- Integration: the tenant-refusal audit row persists and `forecast_targets` is
  unchanged.

## Docs

`docs/operations/model-onboarding.md` and `docs/operations/new-station-by-hand.md`
(exact command in the recipe, order: create -> observations -> declare targets ->
train -> basin -> promote), `docs/plans/540-...` status note, plans README,
`docs/touchpoint-maps.md` station-onboarding entry. Notes in the recipe: promotion
is the only writer of targets on the general route (Nepal onboarding and
calculated-station onboarding also write them); re-running Nepal onboarding
resets declared targets; `import_dhm_delivery stations` re-run refuses once
targets are declared (as it already does after promotion); declaring discharge on
a Swiss BAFU station changes the derived Caravan manifest. Patch version bump.

## Review

One independent reviewer with station-promotion and tenant-write-authority
expertise (`AGENTS.md` review policy). Hold at PR; owner merges.

## Open points

- `--clear` (reset to none): no, not needed for MVP.

## Review log

Round 1 (independent, station-promotion and tenant-authority lens): READY WITH
CHANGES. Blocking finding 1 and findings 2, 3, 7, 8 folded above; nits 4-6 into
the docs note. Not verifiable by reading: live hosts holding ONBOARDING stations
with fallback-only assignments.

## Follow-up (separate plan, not this PR)

Station metadata onboarding: warning/danger thresholds (either parameter),
rating-table onboarding and updates, an admin switch for operational
water-level to discharge conversion, and cross-parameter warnings.
