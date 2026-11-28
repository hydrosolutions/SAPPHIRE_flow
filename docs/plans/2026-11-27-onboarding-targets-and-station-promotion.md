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
- **Forecast binding: option A** — a small command writes one FORECAST binding
  (T5). Station-scoped POINT models on a `recap_combined` host are refused at
  promotion and the limit is documented; the older point models may be
  deprecated later (owner, 2026-11-28).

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
- The target must be one of the values `promote_station --target` accepts (one
  shared constant for both commands) and either be in the station's
  `measured_parameters`, or be `discharge` on a station that measures
  `water_level` (derived through a rating curve; promotion still requires the
  active curve, `station_promotion._needs_rating_curve`).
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
the station route applies. The readiness report's `check_group_and_model` gets the same union in this PR.
It is more than a one-liner: it returns FAIL "station is in no group" before
looking at any assignment and only receives the group store, so the early return
changes and the station store is passed in from `build_station_readiness`.
Known limit, accepted for MVP: the guard counts an ACTIVE assignment, not a
trained artifact. CAMELS-CH-style onboarding writes ACTIVE station assignments
for every discovered station-scope model before training, so such a station
would pass condition 4; the general onboarding route writes the assignment only
after artifact promotion. Document it.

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
is treated as needing weather (fail closed). "Exactly one" is counted as
`fetch_forecast_binding` counts (any status); the condition requires that one
binding to be ACTIVE and, in the relaxed case, also fails on two FORECAST
bindings.

### T4 - Promotion and declared targets agree

If targets were declared, `promote_station --target` must be one of them. This is
a numbered condition evaluated after the ALREADY_OPERATIONAL short-circuit, so
it appears in the output and in the audit `conditions` map. With none declared it
behaves as today. `--target` still defaults to `discharge`: a station declared
`water_level` must pass `--target water_level` (before, promotion silently
overwrote such a station's target; document the change).

### T5 - `bind_station_forecast_source` command

`python -m sapphire_flow.cli.bind_station_forecast_source --tenant T --network N
--code C --nwp-source S --operator O [--apply]`. No supported command writes a
FORECAST binding for a station outside the full Nepal weather setup (group +
scope polygons) or CAMELS bulk onboarding, so without this a weather-free
station cannot satisfy T3 (re-review finding 1, verified).

- Writes exactly one binding through `store_weather_source`: role FORECAST,
  status ACTIVE, extraction type POINT. `S` must be a known forecast source
  (`icon_ch2_eps` today; reuse the store's known-source set, do not duplicate
  it). Refuses a station that already has a FORECAST binding with a different
  source (the store already refuses a role conflict on the same source);
  identical binding is NO CHANGE.
- Dry run by default; tenant isolation with the refusal row committed (same
  pattern as T1); ONBOARDING stations only; one audit row (new
  `AuditEventType.STATION_WEATHER_SOURCE_BOUND`, plain text, no migration).
- Writes no REANALYSIS/OPERATIONAL bindings, no polygon, no Gateway object.
  Models that need weather still need the full setup; this command does not make
  them promotable.

### T6 - Refuse stations the cycle cannot run on a `recap_combined` host

When the deployment's operational past-weather route is `recap_combined`,
`prepare_weather_refresh` raises for any scheduled assignment that is not daily
basin-average (`flows/operational_weather_prepare.py`), and that aborts the whole
cycle for every station. Promotion therefore adds a numbered condition: on such
a host, every active station-scoped assignment of the station must be daily
basin-average, otherwise REFUSED naming the model and the route. On other routes
(`stored_reanalysis`) it is not applicable. Statement of limit in the docs: the
small point models (`linear_regression_daily`, the two fallbacks) cannot be
promoted on a `recap_combined` host; they may be deprecated later. The route is
read from the same deployment config the cycle uses (implementer: find the
single reader, do not re-parse the TOML).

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
- T3: a weather-free model with one ACTIVE FORECAST binding promotes with no
  scope and no other roles; a model with weather features still needs all roles
  and scope; uninstalled model fails closed; two FORECAST bindings fail the
  relaxed condition; a weather-using group model plus a weather-free station
  model gets the full condition.
- T5: dry run writes nothing; apply writes one ACTIVE POINT FORECAST binding and
  one audit row, status stays ONBOARDING; unknown source, OPERATIONAL station,
  different existing FORECAST source and wrong tenant (committed refusal row) are
  refused; repeat is NO CHANGE.
- T6: on `recap_combined` a station-scoped POINT assignment is REFUSED; on
  `stored_reanalysis` it is not; a basin-average daily model passes on both.
- Readiness: `check_group_and_model` sees a direct station assignment with no
  group.
- T4: refusal is evaluated after the already-operational short-circuit and
  appears in the audit `conditions` map.
- T1: tenant check runs before the status and parameter refusals, so nothing
  about another tenant's station leaks and the refusal row is still written;
  `discharge` declared on a water-level-only station is accepted.
- T4: `--target` outside declared targets is REFUSED; inside passes.
- Integration (testcontainer Postgres, as `test_promote_station_pg.py`): declare
  -> station-scoped assignment -> dry-run promotion, with a synthetic basin.
- T2: a station whose only ACTIVE assignments are fallbacks is REFUSED.
- T3: empty model set is not N/A; a weather-free model with no FORECAST binding
  still fails condition 5.
- Walkthrough acceptance (deployment agent reruns after merge; its host uses
  `stored_reanalysis`, so it does not exercise T6): create -> observations ->
  declare target -> bind forecast source -> normal worker run produces the
  station artifact and assignment -> promotion dry run passes everything except
  what is truly absent (basin until imported) -> after basin import and
  `--apply`, one real forecast cycle produces a forecast for the promoted
  station. UNVERIFIED by review: the per-track Gateway path for a weather-free
  station with no polygon on `stored_reanalysis`; the acceptance cycle settles
  it. If it fails, that is cycle work and a separate plan.
- Integration: the tenant-refusal audit row persists and `forecast_targets` is
  unchanged.

## Docs

`docs/operations/model-onboarding.md` and `docs/operations/new-station-by-hand.md`
(exact command in the recipe, order: create -> observations -> declare targets ->
train -> basin -> promote), `docs/plans/540-...` status note, plans README,
`docs/touchpoint-maps.md` station-onboarding entry, `docs/spec/types-and-protocols.md`
(`AuditEventType` list), and the statement of the T6 limit. Notes in the recipe: `declare_station_targets` is the general-route writer of targets
(Nepal onboarding, calculated-station onboarding and the CAMELS adapter also
write them); re-running Nepal onboarding
resets declared targets; `import_dhm_delivery stations` re-run refuses once
targets are declared (as it already does after promotion); declaring discharge on
a Swiss BAFU station changes the derived Caravan manifest. Patch version bump.

## Review

One independent reviewer with station-promotion and tenant-write-authority
expertise (`AGENTS.md` review policy). Hold at PR; owner merges.

## Open points

- `--clear` (reset to none): no, not needed for MVP.
- Size: five small changes in one PR is at the upper end. If the diff passes
  roughly 800 lines, split T5 (+T6) into a second PR; T5 is independent of
  T1-T4 except through T3's acceptance.

## Review log

Round 1 (independent, station-promotion and tenant-authority lens): READY WITH
CHANGES. Blocking finding 1 and findings 2, 3, 7, 8 folded above; nits 4-6 into
the docs note. Not verifiable by reading: live hosts holding ONBOARDING stations
with fallback-only assignments.

Round 2 (fresh reviewer, same lens): NOT READY. Blocking: no operator command
creates the FORECAST binding T3 still requires (owner chose option A, now T5).
Should-fix folded: `recap_combined` whole-cycle abort (T6), ACTIVE-vs-trained
assignment limit documented, water-level-only stations may declare discharge,
test-list contradictions and gaps, readiness change size, T4 placement and
default, docs nits. Not verifiable: live hosts with ONBOARDING stations holding
fallback-only or untrained ACTIVE assignments, or station-scoped POINT
assignments on an OPERATIONAL station of a `recap_combined` host.

## Follow-up (separate plan, not this PR)

Station metadata onboarding: warning/danger thresholds (either parameter),
rating-table onboarding and updates, an admin switch for operational
water-level to discharge conversion, and cross-parameter warnings.
