---
status: READY
created: 2026-11-27
owner: station-onboarding agent
parent: 2026-11-27-small-deployment-validation.md
related: 540-general-station-onboarding-tools.md
---

# Declare station targets while onboarding; promote station-scoped, weather-free models

Base: `origin/main` `d1e81c0da` (rebased 2026-11-30; no overlap with T1-T6 files). One PR, MVP scope (hardening deferred).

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
  (T5). A weather-free model must not abort the cycle (T6 fixes the cycle
  instead of refusing at promotion); forecast sources are `icon_ch2_eps` for Swiss
  walkthroughs and `ifs_ecmwf` for every other one (its ERA5-Land reanalysis binding comes from the
  full weather setup, not from T5)
  (owner, 2026-11-28).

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
station cannot satisfy T3 (round 2 finding 1, verified).

- **Sources (owner, 2026-11-28; code-verified):** `S` is one of `icon_ch2_eps`
  (Swiss) or `ifs_ecmwf` (ECMWF IFS through the Gateway; every non-Swiss
  walkthrough). ERA5-Land is the REANALYSIS role and is not written here. The
  bindings are built by one new public mapping `source -> binding builder` (e.g. in
  `services/station_weather_binding.py`); the `ifs_ecmwf` entry delegates to
  `nepal_onboarding.forecast_binding`, and `icon_ch2_eps` matches the CAMELS
  writer. Do NOT reuse or widen `store/station_store._KNOWN_FORECAST_SOURCES` (a
  private migration-0030 backfill list). Extraction type is **BASIN_AVERAGE** for
  both (the Recap adapter silently drops anything else; POINT gains nothing).
- Reason for exact reuse: the full Nepal weather setup refuses a station whose
  FORECAST binding differs from what it would write (`nepal_onboarding.py`), and no
  command removes a binding. A binding written here must therefore be identical
  to the later full-setup binding.
- Conflict rule (pre-check, before any write): any existing FORECAST binding that
  is not identical (other source, other extraction type, INACTIVE status) is
  REFUSED, and so is any existing row with the same `nwp_source` in another role
  (e.g. `ifs_ecmwf` as REANALYSIS); an identical FORECAST binding is NO CHANGE.
  The store's role-conflict `ConfigurationError` stays a backstop and is mapped
  explicitly to exit 3 (refused); `promote_station`'s generic handler would give
  2. The audit row is written after a successful store call, so a refusal inside
  `engine.begin()` never commits a success row. An unknown `--nwp-source` is a
  usage error, exit 2 (argparse `choices`, as `promote_station --target`).
  RIVER stations only (CAMELS skips weather stations; the cycle selects rivers).
  No row lock: two concurrent runs naming different sources could leave two
  FORECAST bindings, deferred under MVP (Nepal admission locks its rows).
- Dry run by default; tenant isolation with the refusal row committed (same
  pattern as T1); ONBOARDING stations only; one audit row (new
  `AuditEventType.STATION_WEATHER_SOURCE_BOUND`, plain text, no migration; update
  the pinned member list in `tests/unit/types/test_enums.py`).
- Writes no REANALYSIS/OPERATIONAL bindings, no polygon, no Gateway object.
  Models that need weather still need the full setup; this command does not make
  them promotable.
- Harmless to the cycle for a weather-free station even when the named source is
  not ingested on that host (no adapter => the per-track set is empty; a
  weather-free model needs no forcing); its cost is the lock-in above.

### T6 - A weather-free assignment must not abort the forecast cycle

**Owner decision (2026-11-28): if a model declares it needs no weather, the cycle
must not abort.** This replaces the earlier proposal to refuse promotion.

Defect (verified, `flows/operational_weather_prepare.py`): on the selected
operational weather route (`recap_combined`), `prepare_weather_refresh` schedules
every active station assignment, then raises "selected operational weather
requires daily basin-average assignments" for any non-daily or non-basin-average
assignment BEFORE it computes whether the assignment uses any weather. The caller
turns the exception into a fatal exit, so one promoted weather-free POINT station
(`linear_regression_daily`, both fallbacks) stops forecasts for every station. A
second abort path: the time-grid check runs over all scheduled pairs, weather-free
ones included.

Fix (smallest): decide weather need first. **Weather-free means
`past_dynamic_features | future_dynamic_features` is empty** (the T3 definition);
FI models never qualify (the FI adapter requires future forcing), and feature
horizons are not consulted for this decision, so no past-only FI requirement can
be dropped. For a weather-free pair: record
`AssignmentWeatherRequirement(past=None, future=None, ensemble_mode=...)`, skip
the daily/basin-average raise, and leave the pair out of the time-grid
`declarations`. Downstream already handles no requirement
(`assemble_selected_weather` returns empty frames; per-track projection gives
`NoForcingRequired`: no fetch, no polygon lookup). Weather-using assignments keep
every existing refusal unchanged. **Scope: station-scoped pairs only.** Group
pairs share the loop and the `declarations` set, so the exemption is applied to
pairs scheduled from station assignments; group-model behaviour is unchanged
("Not changed" stands). The recorded requirement is mandatory, not optional: a
pair missing from `prepared.assignments` becomes `ASSEMBLY_FAILED`. This touches the live Nepal cycle path, so it
is its own commit with its own regression tests, and the independent code review
covers it explicitly.

No promotion refusal is added. Non-daily weather-free models: the
`RECAP_COMPLETE_DAILY` policy only reaches the future-frame builder, which a
`NoForcingRequired` assignment never calls (read-verified round 4).

## Not changed

Basin, datum, statics and lookback conditions; `promotion_allowed`; tenant
isolation; skill gates; weather/group-model behaviour; model and FI math;
deployment registration. Targets declared or training succeeding never
activates a station; activation stays the separate `promote_station --apply`.

## Tests (contracts)

- **T1:** dry run writes nothing; apply writes the target and one audit row,
  status stays ONBOARDING; refuses OPERATIONAL, a parameter neither measured nor
  derivable, and a wrong tenant (the tenant check runs first, so nothing about
  another tenant's station leaks and the refusal row is written); repeat is NO
  CHANGE; `discharge` on a water-level-only station is accepted.
- **T2:** a station-assigned ACTIVE model satisfies condition 4; INACTIVE does
  not; a group assignment still does; both give the sorted union; a station whose
  only ACTIVE assignments are fallbacks is REFUSED. Readiness
  `check_group_and_model` sees a direct station assignment with no group.
- **T3:** a weather-free model with one ACTIVE FORECAST binding passes with no
  scope and no other roles; the same station without a FORECAST binding fails; an
  empty model set is not relaxed; two FORECAST bindings fail the relaxed
  condition; a model with weather features still needs all roles and scope; an
  uninstalled model fails closed; a weather-using group model plus a weather-free
  station model gets the full condition.
- **T4:** `--target` outside the declared target is REFUSED, inside passes; the
  condition is evaluated after the already-operational short-circuit and appears
  in the audit `conditions` map.
- **T5:** dry run writes nothing; apply writes one ACTIVE BASIN_AVERAGE FORECAST
  binding (`icon_ch2_eps` and `ifs_ecmwf` each equal to the existing writers'
  binding) and one audit row, status stays ONBOARDING; refused with exit 3:
  OPERATIONAL station, any non-identical existing FORECAST binding (other source,
  other extraction type, INACTIVE), same source in another role, wrong tenant
  (committed refusal row); unknown source is exit 2; repeat is NO CHANGE; a
  station bound by T5 is accepted unchanged by the later Nepal full weather setup.
- **T6** (red first against the unfixed code, at both levels):
  - Unit, `prepare_weather_refresh`: a weather-free POINT (and a non-daily)
    station-scoped assignment no longer raises; the pair IS in
    `prepared.assignments` with `past` and `future` both `None` and is absent from
    `specs`, `projections` and the resolver's bindings; a weather-free assignment
    whose (fake) model declares a `time_grid` no longer trips the grid check
    (no real model sets one); a weather-using POINT assignment still raises exactly
    as before; a mixed schedule keeps the weather-using requirements intact; group
    pairs behave as before.
  - Cycle level: one case reusing `_run_selected_cycle`
    (`tests/unit/flows/test_selected_weather_cycle.py`) with `group_run=False`,
    `weather_legs="unused"` and a POINT model asserts the cycle does not abort and
    a forecast is stored, next to a weather-using station that still forecasts.
- **Integration** (testcontainer Postgres, as `test_promote_station_pg.py`):
  declare -> station-scoped assignment -> dry-run promotion with a synthetic
  basin; for T1 and for T5 the tenant-refusal audit row persists and the target or
  bindings are unchanged.
- **Walkthrough acceptance** (deployment agent reruns after merge; its host uses
  `stored_reanalysis`, so it does not exercise T6, which the tests above cover):
  create -> observations -> declare target -> bind forecast source -> normal
  worker run produces the station artifact and assignment -> promotion dry run
  passes everything except what is truly absent (basin until imported) -> after
  basin import and `--apply`, one real forecast cycle produces a forecast for the
  promoted station. Read-verified: that host has no forecast adapter configured, so
  the cycle runs observation-only and a binding naming a non-ingested source
  causes no failure; the run confirms it.
- Enum pin: update `tests/unit/types/test_enums.py` for the two new audit types.

## Docs

`docs/operations/model-onboarding.md` and `docs/operations/new-station-by-hand.md`
(exact commands in the recipe), `docs/plans/540-...` status note, plans README,
`docs/touchpoint-maps.md` station-onboarding entry, `docs/spec/types-and-protocols.md`
(`AuditEventType` list, with both new members, as `RATING_CURVE_STORED` has), the
`AuditEventType` docstring in `types/enums.py`, the audit-type list in
`docs/touchpoint-maps.md`, and a cycle note for T6 in
`docs/standards/orchestration.md`. Also state: the readiness report's
`weather_bindings` check still requires every role, so a T5-only weather-free
station shows weather FAIL there while promotion passes it (report facts, not
verdicts). The recipe order becomes
create -> observations -> declare targets -> bind forecast source -> train ->
basin -> promote, with the exact `--nwp-source` per region (`icon_ch2_eps` Swiss,
`ifs_ecmwf` otherwise). Notes in the recipe: `declare_station_targets` is the general-route writer of targets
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
  roughly 800 lines, split T5 and T6 into a second PR. Ordering rule: T6 must land with or before
  T3, because T3 makes weather-free stations promotable and, on a `recap_combined`
  host, one such station would abort every forecast until T6 is deployed; T3's
  binding rule also has no supported writer without T5. Otherwise PR 1 must not be
  deployed on `recap_combined` hosts until PR 2 has merged. The walkthrough
  acceptance waits for both. T6 is its own commit either way.

## Review log

Round 1 (independent, station-promotion and tenant-authority lens): READY WITH
CHANGES. Blocking finding 1 and findings 2, 3, 7, 8 folded above; nits 4-6 into
the docs note. Not verifiable by reading: live hosts holding ONBOARDING stations
with fallback-only assignments.

Round 2 (fresh reviewer, same lens): NOT READY. Blocking: no operator command
creates the FORECAST binding T3 still requires (owner chose option A, now T5).
Should-fix folded: `recap_combined` whole-cycle abort (T6, later turned into a
cycle fix by owner decision), ACTIVE-vs-trained
assignment limit documented, water-level-only stations may declare discharge,
test-list contradictions and gaps, readiness change size, T4 placement and
default, docs nits. Not verifiable: live hosts with ONBOARDING stations holding
fallback-only or untrained ACTIVE assignments, or station-scoped POINT
assignments on an OPERATIONAL station of a `recap_combined` host.

Round 3 (narrow review of T5/T6): NOT READY on the first text. Folded: sources
are `icon_ch2_eps` and `ifs_ecmwf` (owner), BASIN_AVERAGE not POINT, no reuse of the
private known-source set, full conflict rules and exit 3, T6 changed from a
promotion refusal to a cycle fix (owner: a weather-free model must not abort the
cycle), second abort path (time grid) covered, recipe order, enum test, size and
wording notes. Unverified: non-daily weather-free model under
`RECAP_COMPLETE_DAILY`; live `recap_combined` hosts with such assignments.

Round 4 (fresh narrow review of T5/T6): READY WITH CHANGES, nothing blocking. T5
and T6 designs verified against the code (downstream handling of a recorded
weather-free pair, binding reuse, circular imports, enum pin). Folded: same-source
other-role pre-check and audit-after-store ordering, exit codes, station-only T6
scope, weather-free definition pinned to T3, cycle-level and Postgres tests,
split-PR ordering rule, consolidated test list, docs and wording fixes. Deferred as
nits: row lock. Unverified: group-path consumers (out of scope after the station-only
scope), live `recap_combined` hosts, legacy-adapter host with a wrong-region source.

## Follow-ups (separate plans, not this PR)

**F1 - Drop the placeholder forecast binding (owner asked to keep this, 2026-11-29).**
The cycle demands exactly one FORECAST binding for every OPERATIONAL station
(`run_forecast_cycle.py` `fetch_forecast_binding`, failing the station if absent),
even when every active model of that station needs no weather. T5 exists only to
satisfy that. Remove the requirement for stations whose active models are all
weather-free, then retire T5's command and T3's binding rule. Touches station
selection at the start of every cycle: own plan, own review. Revisit when T5/T6
have merged; a binding already written by T5 can simply stay (harmless).

**F2 - Station metadata onboarding.**

Station metadata onboarding: warning/danger thresholds (either parameter),
rating-table onboarding and updates, an admin switch for operational
water-level to discharge conversion, and cross-parameter warnings.
