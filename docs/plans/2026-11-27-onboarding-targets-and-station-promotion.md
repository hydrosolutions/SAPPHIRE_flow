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
--code C --targets discharge[,water_level] --operator O [--apply]`.

- Dry run by default; `--apply` writes. Same conventions as `create_station` and
  `promote_station`: `--config`/`SAPPHIRE_CONFIG`, `resolve_run_principal`,
  `enforce_tenant_isolation` (refusal audit row on mismatch), exit codes
  0 ok / 2 usage / 3 refused.
- Refuse unless the station is ONBOARDING. An OPERATIONAL station's targets are
  not editable here (changing live forecasting is out of scope).
- Targets must be a non-empty subset of the station's `measured_parameters`
  and of the parameters `promote_station --target` accepts.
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
`basin_importer` already uses. INACTIVE assignments stay excluded. Condition 4's
text and `check_group_and_model` wording say "assignment", not "group", where
the station route applies. (If the readiness-report change exceeds a few lines,
list it as a follow-up instead.)

### T3 - Weather condition follows the model

Condition 5 becomes not-applicable (passes, detail says why) when no resolved
active model declares past or future dynamic weather features, so neither
`--weather-scope` nor a Gateway polygon is needed. If any active model needs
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
- Walkthrough acceptance (deployment agent reruns after merge): declared target,
  normal worker run produces the station artifact and assignment, promotion
  dry run passes everything except what is truly absent (basin until imported).

## Docs

`docs/operations/model-onboarding.md` and `docs/operations/new-station-by-hand.md`
(exact command in the recipe, order: create -> observations -> declare targets ->
train -> basin -> promote), `docs/plans/540-...` status note, plans README,
`docs/touchpoint-maps.md` station-onboarding entry. Patch version bump.

## Review

One independent reviewer with station-promotion and tenant-write-authority
expertise (`AGENTS.md` review policy). Hold at PR; owner merges.

## Open points

- Whether `declare_station_targets` should also accept `--clear` (reset to
  none). Recommendation: no; not needed for MVP.
- Readiness report (`check_group_and_model`) group-only blind spot: fold in only
  if trivial (see T2).
