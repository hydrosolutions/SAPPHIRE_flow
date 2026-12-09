---
status: DRAFT
created: 2026-12-09
---

# Level correction: align the automatic gauge with the manual series

Training discharge comes from the manual gauge (3 readings a day, delivered
late) converted with the rating tables, which belong to the manual gauge's
datum. Live forecasting uses the nearby automatic level sensor. It should share
the reference elevation but may not. A hydrologist needs an MVP way to (1)
diagnose how automatic and manual stage relate, (2) apply a correction to the
automatic stage, before the rating table, in training and in forecasting, and
(3) record a corrected reference (surveyed datum) when the two gauges do not
share one. Cases 2 and 3 use one mechanism with a different `basis`.

## Verified starting point

Checked against `origin/main` (worktree `docs/545-level-correction`), 9 December 2026.

| Topic | What exists today |
|---|---|
| Observation storage | One `observations` table (`db/metadata.py:601`). `source` is `measured`, `manual_import`, `rating_curve_derived` or `component_derived` (`types/enums.py:280`). The unique key includes `source`, so a manual and an automatic `water_level` row at the same timestamp can coexist. Raw values are stored as delivered. |
| Manual vs automatic series | No explicit series identifier. The DHM delivery import stores only **discharge** as `manual_import` (`services/dhm_discharge_delivery.py:120`) plus rating tables (`cli/import_dhm_delivery.py:307`). Manual **stage** readings are not stored anywhere I could find. Owner: manual station data have no automatic ingest; DHM staff deliver them periodically and they are onboarded by hand. Native automatic level is `measured` `water_level` (`services/rating_derived.py:99`). |
| Level to discharge | `RatingConverter` (`services/rating_conversion.py`). Forecast path: `services/rating_derived.py::derive_rating_sample` (measured level, plus `reference.offset_m` unless owner-assumed same zero, then `convert_provisional_level`), assembled by `services/rating_inputs.py` and `flows/_native_rating.py`. Offline path: `cli/load_station_observations.py derive-discharge`. |
| Rating versioning | `rating_curves` has `version`, `valid_from`, `valid_to`, one active curve per station (`db/metadata.py:703-753`). Curves are selected by time (`select_eligible_rating`). |
| Existing offsets and datums | `stations.water_level_datum_masl` and gauge type: ONE fixed value per station, used for QC and for loading levels (`types/station.py:54`, `services/qc_datum.py`, Plan 403). `RatingReferenceProof.offset_m` (`types/rating_reference.py`): constant per feed/curve binding, evidence-gated, no validity period, no stage pairing. `observations.rating_curve_correction_version` is a nullable column nothing populates (`db/metadata.py:628`); the plan does not use it. |
| Time-limited stage correction | **Does not exist.** Verified: no `level_correction` anywhere in `src/` or `alembic/`; grep hits only a design note. |
| Training source | `services/training_data.py:450-457` reads only **stored** rows of the `forecast_targets` parameter (default `discharge`, `qc_passed`), with no source filter. For Nepal that is the manual-converted `manual_import` series. There is no corrected-automatic option, and a correction applied only at read time never reaches training. |
| Conversion call sites | Real conversions: `services/provisional_discharge.py:125-127` (level plus `offset_m`), `services/rating_derived.py` (~line 126), `services/station_rating.py:148-167` (`derive_discharge`), inverse in `api/forecast_peak_comparison.py:249` (discharge to level, subtracts `offset_m`). Not conversions: `services/rating_delivery.py:144` validates a curve's own first point (curve-internal, exempt); `services/station_promotion.py:191` only reads stored derived rows (consumer; sees corrections after M5 recompute). |
| Datum in the conversion path | `stations.water_level_datum_masl` appears in none of `rating_conversion.py`, `rating_derived.py`, `provisional_discharge.py` (grep). It is applied at QC and at load (`services/station_observation_load.py`), not at conversion. |
| History versioning | `store/observation_version_store.py` archives overwritten observation values per superseding **rating curve** (`archive_observation_values(observations, superseded_by_curve_id)`, table `observation_versions`). It is keyed on a curve id, so reuse for corrections needs a small extension (M5). |
| API and roles | `AccessTokenRole` is consumer / reviewer / admin and GET-only (`types/enums.py:366`, Plan 401 D1). Human accounts exist: OIDC bearer-token identity (`api/human_auth.py::require_human_principal`, issuer and subject in `user_external_identities`) resolves to a `HumanPrincipal` with per-station `StationGrant` rows in `human_station_grants`, whose permission is the code enum `HumanPermission` REVIEW / PUBLISH, mirrored by a DB CHECK (`types/human_auth.py`, `store/human_identity_store.py`, `db/metadata.py:2736-2761`). `users.role` is a separate free label (`forecaster` on creation, CHECK at `db/metadata.py:2714`) that no capability check reads (unverified beyond the store code). Capabilities are not stored as role bundles today. There is no browser sign-in or session: the only human identity path is an OIDC bearer header (`api/human_auth.py`); the dashboard is a mockup. Existing mutations: publish/withdraw (`api/routes/forecast_publication.py:208`, `HumanPermission.PUBLISH`), alert acknowledge (501), and CLI writers with dry run, `--apply`, tenant check and audit (`cli/load_station_observations.py`, `cli/create_station.py`). |
| Audit and tenancy | `AuditEventType` is additive (`types/enums.py:394`, e.g. `RATING_CURVE_STORED`). `enforce_tenant_isolation` and `resolve_run_principal` guard CLI writes. The DHM delivery import locks the tenant row (`tenants.lock_tenant`, `services/dhm_discharge_delivery.py:109`), checks existing rows and refuses collisions (`DeliveryCollisionError`), and is operator-run and file-based (`cli/import_dhm_delivery.py`). |
| Migrations | Alembic, hand-written SQL via `op.execute`, mirrored in `db/metadata.py`. Head is `0102` (`alembic/versions/0102_artifact_serving_config.py`). Live-DB migration is HIGH RISK. |
| Mockup | `docs/design/admin-dashboard-mockup.html`, tab `align`, already reflects this plan as of this revision (see Mockup). |

## Decisions

1. Correct in stage space on the automatic series, never in discharge space.
   Raw readings are never modified; the correction is a visible layer.
2. One list of level-correction records per station. Stored method is only
   `constant` or `linear` (offset plus slope on stage); no quadratic. Typing
   values by hand is a way to fill the parameters, not a third method.
3. Record fields: station, series (automatic `measured` `water_level`), method,
   parameters, checked stage range (min and max of the paired readings; NULL
   for `surveyed_datum`), `valid_from`, `valid_to` (NULL = open), `basis`
   (`estimated_from_pairs` | `surveyed_datum`), reason, who, when, `surveyed_by` and `survey_date` (nullable; required when basis is
   `surveyed_datum`), and an optional `stacks_on_proof_offset`
   acknowledgement (decision 9).
4. For `estimated_from_pairs`, outside the checked range the correction holds
   its value at the nearest edge (no slope extrapolation) and the diagnose view
   flags "above checked range" (flood peaks are rarely covered by three
   readings a day). A `surveyed_datum` record has no range; hold-at-edge does
   not apply.
5. Diagnose pairs each manual reading one-to-one with the nearest automatic
   reading inside a window (default plus or minus 30 min, configurable; an
   automatic reading is used at most once). Fast-change rule: drop a pair when
   the automatic stage changes by more than 0.05 m per hour across the window
   (default, configurable). Statistics: median difference for constant;
   Theil-Sen for linear. Linear is proposed only with at least 20 pairs and a
   stage span of at least 0.5 m (defaults, configurable); otherwise propose
   constant and say why. Computed on demand; no background job, no refit, no
   drift alarm (deferred).
6. Lifecycle is add and end only. A change is end plus add in one transaction.
   Nothing is deleted or updated in place, so there is no `superseded_at`.
7. A change to a past period recomputes stored derived history; issued
   forecasts are not rewritten.
8. Training source: manual-converted until the overlap is sufficient, then the
   corrected automatic series, chosen per station by a lead hydrologist or an administrator and recorded.
   Where a `manual_import` discharge row and a derived row share a timestamp,
   readers use only the source selected for that station (explicit setting,
   default manual); rows of the other source are ignored, never mixed. The
   setting is stored in M1 (`stations.discharge_source`, `manual_import` |
   `rating_curve_derived`, default `manual_import`), changed only by an
   action of a lead hydrologist or an administrator, with an audit row.
   One shared helper returns a station's selected discharge source, and every
   reader of stored discharge that lacks a source filter today uses it:
   training (`services/training_data.py:450`), hindcast
   (`services/hindcast.py:654,975`), skill (`flows/compute_skills.py:141`),
   onboarding (`services/onboarding.py:261,794,873,920`), the observation alert
   checker (`services/observation_alert_checker.py:53`), track assembly
   (`services/track_assembly.py:325,381`). Chosen over declaring skill and
   hindcast out of scope: derived rows already coexist with manual rows at the
   same timestamp (source is in the unique key; written by
   `cli/load_station_observations.py:725` and `services/station_rating.py:167`),
   so unfiltered readers would silently mix sources and skill numbers become
   unreadable. The cost is one small function and one filter argument per
   reader, and a test that no reader mixes sources. If a station has only one
   source present the helper returns it, so current behaviour is unchanged.
9. Stage frame: the rating sees `raw stage + effective offset`, where the
   effective offset is 0 for an owner-assumed same-zero reference and the
   proof's `offset_m` otherwise (`services/rating_derived.py:130`,
   `services/provisional_discharge.py:125`, `api/forecast_peak_comparison.py:246`;
   the frozen-history SQL in migration 0095 does the same). Fitting, the
   checked range and application use that frame, so a stored record is the
   residual after the effective offset. Stacking guard: if the effective offset
   is not 0, saving or applying a correction is refused unless the record
   carries the explicit `stacks_on_proof_offset` acknowledgement; the diagnosis
   is computed in the same frame.
10. `surveyed_datum` records do not duplicate Plan 403's
    `stations.water_level_datum_masl`, which stays the absolute gauge zero for
    QC and loaders (not in the conversion path, see table). A `surveyed_datum`
    record is a time-limited constant shift of the automatic series onto the
    manual gauge's reference; the two never feed each other.
11. Leakage (fitting and scoring on the same overlap) is documented only, not
    enforced or flagged in skill or hindcast (non-goal). The diagnosis and the
    record show the pair period, so a reviewer can see it.
12. No record means no behaviour change anywhere.
13. Roles (owner decision). Code checks capabilities, never role names; roles
    are named bundles of capabilities held in config or the database, so a role
    can be added without code changes. MVP bundles: Hydrologist (consultants
    included) = View + Review. Lead hydrologist (shift lead and head merged) =
    Hydrologist + Correct data + Publish + Manage (approve models and
    onboarding, end any correction, choose the discharge and training source).
    Administrator = Administer (users, tokens, stations, imports, deployment),
    no forecast decisions. Grants are per station; logins are per person, so
    the audit has one identity per person. New capability "Correct data" covers
    level corrections (this plan) and single operational readings (M6).
14. A correction is effective when the lead hydrologist accepts the
    preview; no second-person confirmation in the MVP. Every record stores who
    and why and can only be ended, never edited. The record carries a nullable
    `confirmed_by` and `confirmed_at` from M1 (unused in the MVP) so a later
    confirmation step needs no rework. Surveyed-datum, linear and offsets above
    0.5 m are preview warnings for the lead, not a permission gate.

## Milestones

Each merges alone. Every code commit bumps the patch version. M3 depends on M0;
M1, M2, M4a and M5 do not (hand entry with `surveyed_datum` needs no pairs).

### M0. Manual stage import (operator-run, file-based)

Scope: a CLI like `cli/import_dhm_delivery.py` and `cli/load_station_observations.py`:
dry run by default, `--apply`, tenant check, one audit row, a tenant lock and a
`delivery_id`. It stores manual stage readings as `water_level` rows with
`source=MANUAL_IMPORT` (the unique key lets them coexist with `measured`) and
applies no transformation of its own: each file declares its stage reference
(gauge-relative or metres a.s.l.) and the importer converts only by that
declaration. Idempotent: re-importing a file is a no-op; a differing value for
an existing key is refused as a collision, as the DHM import does. The generic
loader is not reused as is (`station_observation_load.py` defaults to
`measured` and can transform). Automation of delivery is an explicit non-goal.

Input structure (from sample deliveries; no data values or paths recorded
here). Manual stage: text files `GHT_<station>.txt`, line 1 "Staff Gauge
Readings of Station: <id> in m", then year lines, then rows
`dd/Mon/yyyy,HH:MM,stage_m`, three readings a day (08:00, 12:00, 16:00) in local
Nepal time (UTC+05:45), about 50,000 lines for a long record. Siblings
`DFL_<id>.txt` (daily flow) and `RT_<id>.txt` (rating tables, header lines
then stage, discharge) are other imports. Automatic sensor: `10 MIN RLS *.csv`,
header `dateTime (UTC),value (m)`, 5 to 10 minute readings; the date format
differs between files (`2024-01-01 00:00:00` vs `13/09/2024 7:05`) and rows can
be unsorted, so the importer takes an explicit date format per file and sorts.
DHM also supplies `hourly_discharge.csv` with `Corrected_Gauge_Height_m` and
flags, DHM's internal correction for the manual gauges (method unknown). It is
a separate DHM product and is never ingested as the automatic series (open
question 2b). The sample rating tables dated 2026-12-01 are not
yet loaded; loading them enables M2 and M3 testing.

Orchestrator exploratory check (not validated; same-day pairing; assumes NPT =
UTC+05:45): 2024 and 2025 at stations 450 and 280 gave about 2,000 pairs each,
medians within 1 to 3 cm, about -3 cm stage dependence above 5 m at 450, and
manual pairs up to about 11 m. "Above checked range" is rarer than assumed but
still handled (decision 4).

Tests: parse errors, local-to-UTC (UTC+05:45), per-file date format and sorting,
idempotent rerun, collision refused, dry run writes nothing, tenant isolation.

Exit: full suite; `GHT_450` and `GHT_280` for 2024 and 2025 imported in dry run
and the row counts compared with the files.

### M1. Storage, type and pure apply function (HIGH RISK: live-DB migration)

Scope: table `level_corrections` (id, station_id FK, series, method,
offset_m, slope, pivot_stage_m, checked_min_m, checked_max_m, valid_from,
valid_to, basis, stacks_on_proof_offset, reason, created_by, created_at).
Adds `surveyed_by`, `survey_date` and `stations.discharge_source`
(decision 8). GRANTs for `sapphire_worker` and `sapphire_api` follow
`alembic/versions/0079_native_rating.py:106` (guarded by `pg_roles`
existence; write only to the role that runs the admin CLI, read for the
others; exact grants fixed in M1 review). CHECKs: method/basis values, nullable
`confirmed_by` and `confirmed_at` (decision 14), survey
fields present for `surveyed_datum`, finite numbers, `valid_to > valid_from`, range
present for `estimated_from_pairs` and NULL for `surveyed_datum`. Overlap: a
partial unique index allowing one open-ended record per station and series
(mirrors `uq_rating_curves_station_active`), plus a check for closed periods
inside the store under a station row lock (the `lock_tenant` pattern); no
`btree_gist`. Frozen dataclass `LevelCorrection` with `__post_init__`
invariants; pure `apply_level_correction(level, at, records)` returning the
value, the record id or None, and an `above_range`/`below_range` flag; inverse
`remove_level_correction(corrected, at, records)` for the discharge-to-level
path. Store Protocol and `PgLevelCorrectionStore`.

Touchpoints: `db/metadata.py`, `alembic/versions/0103_level_corrections.py`,
`types/`, `store/`, `docs/spec/types-and-protocols.md`, `docs/touchpoint-maps.md`
(Persistence / API write path).

Tests: constant, linear, edge holding, `valid_from`/`valid_to` boundaries,
apply/remove round trip, overlap rejection (open-ended and closed), no-record
identity; integration test of constraints against the PostGIS container.

Exit: suite green; migration up and down on a copy of a staging dump; no
existing table changed.

### M2. Apply in forecasting and derive-discharge (HIGH RISK: material scientific behaviour, replaces a live SQL function)

Scope: first enumerate every level-to-discharge and discharge-to-level call
site (`grep` for `RatingConverter`, `.convert(`, `.inverse(`,
`convert_provisional_level`, `convert_level_to_discharge`) and list each in the
PR as corrected or documented exempt. Known sites, verified above:
`services/rating_derived.py` and `services/provisional_discharge.py:125-127`
(correct), `services/station_rating.py:148-167` (correct), the inverse in
`api/forecast_peak_comparison.py:249` (must subtract the correction too),
`services/rating_delivery.py:144` (exempt, curve-internal),
`services/station_promotion.py:191` (exempt, reads stored rows). Also:
`services/skill/rated_thresholds.py:88,92` (convert and inverse on threshold
values; frame decision: thresholds are defined on the manual gauge's
reference, so they stay uncorrected, exempt, and the module says so);
`store/rating_derived_store.py:630` (`select_eligible_rating` in reconcile,
selection by time only, exempt); validation-only sites
`cli/import_dhm_delivery.py:337`, `store/rated_threshold_codec.py:80`,
`services/station_rating.py:126,175,180` (curve validity checks, exempt).
Correction is
applied after the effective offset and only on automatic `measured` levels. Rating input
lineage records which correction record fed a forecast. Saving or applying a
record obeys decision 9. With no record the outputs are identical. Training is
not touched here (M5).

Reconciliation and history (`store/rating_derived_store.py`): live-read
fingerprints are held until reconciliation persists them into
`rating_derived_discharge` (around line 209), so the correction must be part
of what is fingerprinted and persisted. The frozen-history SQL
(`forecast_rating_input_history` in migration 0095, read in full) computes
`adjusted_level = value + effective offset` and checks extrapolation and curve
endpoints against it, so a correction that moves a stage across a rating-table
endpoint could wrongly reject history. A new Alembic revision replaces that
function (`CREATE OR REPLACE`, re-issuing its REVOKE/GRANT as 0095 does at its
end) so it adds the stored correction (from the lineage) to the adjusted
level; add a test with a correction crossing a
table endpoint through both forecast issuance and history retrieval.

Tests: golden test with no records; with a record, expected shifted discharge;
the inverse path round-trips; lineage names the record; the refusal when
`offset_m != 0` without acknowledgement.

M2 ships a documented test-only insert path (test helper plus an admin SQL
snippet in the PR) so staging can create one record before M4a.

Exit: suite green; frozen rating-history fixtures unchanged
(`docs/touchpoint-maps.md`, "Forecast-specific frozen rating history"); the
grep-based site list in the PR shows every site corrected or exempt with a
reason.

### M3. Diagnose endpoint, read-only (needs M0)

Scope: `GET /api/v1/stations/{id}/level-correction/diagnosis?from=&to=&window=`
with station scope and tenant isolation like the other station GET routes
(`api/routes/api_stations.py`). Returns pairs (manual, automatic, delta,
timestamps), pairs dropped and why, median, spread, Theil-Sen, the proposed
record (decision 5 rules, with the reason when linear is not proposed), the
share of recent automatic readings above the checked range, and the pair period.

Tests: one-to-one pairing, fast-change drop, min-pair and min-span rules,
median and Theil-Sen on synthetic data with a known offset, "too few pairs"
status, out-of-scope station gives 404.

Exit: OpenAPI/contract test updated; timing measured on the first real delivery (needs M0 data).

### M4a. Write routes: add and end (HIGH RISK: user-visible behaviour, authorization)

Scope: API routes plus an administrator CLI fallback. Operations: preview (dry
run returning decision 14 warnings, discharge change at typical levels, days
recomputed), add, end, and change (end plus add in one transaction). New `AuditEventType` members; every write stores the person,
reason and time. Until M4b, staff reach the routes only through a client that
supplies their bearer token.

Authentication: reuse the review/publish pattern (OIDC bearer identity per
person, `require_human_principal`, then `require_human_station_permission` in
`api/human_auth.py`). Add capability `correct_data` and the other bundle
capabilities to `types/human_auth.py`; `HumanPrincipal.allows` hard-codes that
PUBLISH implies REVIEW, which becomes a capability lookup. Store roles as
bundles (table or config; a grant is station plus role) and replace the
`ck_human_station_grants_permission` CHECK (`db/metadata.py:2761`) in a new
revision. Routes: `POST /api/v1/stations/{id}/level-corrections` (plus preview
and end), guarded by the capability. Grants are created through
`PgHumanIdentityStore.grant` (`store/human_identity_store.py:143`).

Fallback CLI (usable before M4b): `WritePrincipal` via `resolve_run_principal`
(`services/write_principal.py:47`) and `enforce_tenant_isolation`, with an
explicit `--actor` argument checked against a registered user; the audit row
records that person. Overlap check under the station lock (M1).

### M4b. Browser sign-in (named dependency, not in this MVP)

Owned by the dashboard work: per-person registered accounts now, institutional
SSO later. Until then corrections use M4a clients or the CLI (question 1b).

Tests (M4a, through the API): allowed write (lead hydrologist with the station grant) and denied
writes (hydrologist without Correct data, a lead without a grant for that
station, other tenant, administrator, API token); overlap rejected;
end-then-add leaves no gap or overlap; change is atomic; audit row names the
person; preview writes nothing.

Exit: suite green; write-path, audit, human-auth touchpoint maps updated.

### M5. History recompute and training source

Scope: after a record is added or changed with `valid_from` in the past, an
explicit dry-run-first command re-derives stored `rating_curve_derived`
discharge in the affected window (the `derive-discharge` path, same QC) and
archives the overwritten values through `observation_versions`, extending
`PgObservationVersionStore` (now keyed on a superseding curve id) to also
carry a superseding correction id. Raw level rows are untouched; issued
forecasts and their lineage are untouched. Curve choice: the derive CLI uses
ONE curve for the whole window (`cli/load_station_observations.py` around
650-716), skips out-of-range stages and upserts only the rows it emits. For a
window spanning several rating versions, recompute per interval with the curve
valid at each timestamp (`select_eligible_rating`). Where a correction now
pushes a stage out of range, the previously derived row is retired (archived
in `observation_versions` and removed from the usable set), not left stale. Source selection is the per-station `discharge_source` of decision 8, never
inferred; M5 adds its audited administrator command and wires the shared
helper into every reader listed there. This lives in M5 because training reads
stored rows only (`services/training_data.py:450-457`).

Tests: no reader mixes sources; a past record changes derived rows in the window only; rerun is
idempotent; old values are archived; issued forecasts unchanged; training with
the setting on manual and on derived picks exactly one source per timestamp.

Exit: staging dry run on one station, counts reviewed by the owner.

### M6. Correct single operational readings (later)

Sketch only, outside M1 to M5. A lead hydrologist flags or fixes one reading
through a separate audited layer (`reading_corrections` keyed on the
observation id; reason, who, when; ended-never-edited). Raw rows stay unchanged;
readers use the decision 8 helper pattern. Needs its own plan.

## Risks and non-goals

- A wrong correction silently shifts every forecast; records are explicit and
  per station, lineage names the record, warnings show in the preview.
- A datum error looks like an offset, and paired-reading coverage at high stage
  limits the correction; warnings cannot detect either.
- GHT and RT datums are believed identical, but rating tables may contain
  errors; a bad table shows as a stage-dependent discharge bias, which the
  stage-only diagnose view cannot detect.
- Non-goals: automating manual data delivery or import, second-person
  confirmation (later, `confirmed_by`), quadratic or rating-shape fixes,
  correction in discharge space, automatic refitting, drift alarms, leakage
  flagging in skill or hindcast, correcting the manual series, changing rating
  tables, rewriting issued forecasts.

## Open questions for the owner

1b. Is the dashboard sign-in already planned elsewhere, and who builds it?
   Recommendation: build it as its own small plan before the dashboard goes to
   staff; until then corrections go through M4a clients or the command line.
1. Individual accounts? One login per person (for audit) and grants per
   station. Recommendation: the administrator creates each account and grants
   with the existing commands; no shared logins for lead hydrologists.
2. File format (answered by the samples): the `GHT_<station>.txt` files of M0,
   imported as they are; station code and stage reference come from the command line.
2b. `Corrected_Gauge_Height_m` is DHM's internal correction for the manual
   gauges, method unknown. Recommendation: treat it as a separate DHM product,
   never the automatic series; ask DHM how it is made before M2 goes live.
3. Should a surveyed datum also update the gauge zero? Recommendation: no, only
   when the sensor itself moved.
4. Pairing window and fast-change limit? Recommendation: 30 min and 0.05 m/h.
5. Swiss stations too? Recommendation: mechanism is generic, start with one
   Nepal station; M0 is Nepal only, Swiss manual import is a named follow-up.

## Mockup

The mockup reflects this plan; if they diverge, the plan wins.
