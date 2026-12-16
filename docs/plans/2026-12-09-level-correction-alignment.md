---
status: READY
ready_scope: Stage 1 only (M0, M1, M3). Stage 2 (M2, M4a, M5, M6) is NOT READY and must not be implemented.
created: 2026-12-09
ready_set: 2026-12-09 by the orchestrator on the owner's instruction after Claude and Codex review rounds; Stage 1 exit still needs independent patch reviews per AGENTS.md.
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

The plan has two stages. **Stage 1** (READY, owner's instruction 2026-12-09) gives hydrologists the
diagnosis and a stored, audited record, and touches no live forecasting or
training. **Stage 2** (NOT ready) applies corrections in live paths and needs
its own design review plus an owner-commissioned high-risk review.

## Verified starting point

Checked against `origin/main` (worktree `docs/545-level-correction`), 9 December 2026.

| Topic | What exists today |
|---|---|
| Observation storage | One `observations` table (`db/metadata.py:601`). `source` is `measured`, `manual_import`, `rating_curve_derived` or `component_derived` (`types/enums.py:280`). The unique key includes `source`, so a manual and an automatic `water_level` row at the same timestamp can coexist. Raw values are stored as delivered. |
| Manual vs automatic series | No explicit series identifier. The DHM delivery import stores only **discharge** as `manual_import` (`services/dhm_discharge_delivery.py:120`) plus rating tables (`cli/import_dhm_delivery.py:307`). Manual **stage** readings are not stored anywhere I could find. Stage 1 stores them in their own table, not in `observations`: manual rows there would leak into the source-blind polling cursor, QC grouping, native QC recovery, forecast targets, training, onboarding baselines and consumer routes. Owner: manual station data have no automatic ingest; DHM staff deliver them periodically and they are onboarded by hand. Native automatic level is `measured` `water_level` (`services/rating_derived.py:99`). |
| Level to discharge | `RatingConverter` (`services/rating_conversion.py`). Forecast path: `services/rating_derived.py::derive_rating_sample` (measured level, plus `reference.offset_m` unless owner-assumed same zero, then `convert_provisional_level`), assembled by `services/rating_inputs.py` and `flows/_native_rating.py`. Offline path: `cli/load_station_observations.py derive-discharge`. |
| Rating versioning | `rating_curves` has `version`, `valid_from`, `valid_to`, one active curve per station (`db/metadata.py:703-753`). Curves are selected by time (`select_eligible_rating`). |
| Existing offsets and datums | `stations.water_level_datum_masl` and gauge type: ONE fixed value per station, used for QC and for loading levels (`types/station.py:54`, `services/qc_datum.py`, Plan 403). `RatingReferenceProof.offset_m` (`types/rating_reference.py`): constant per feed/curve binding, evidence-gated, no validity period, no stage pairing. `observations.rating_curve_correction_version` is a nullable column nothing populates (`db/metadata.py:628`); the plan does not use it. |
| Time-limited stage correction | **Does not exist.** Verified: no `level_correction` anywhere in `src/` or `alembic/`; grep hits only a design note. |
| Training source | `services/training_data.py:450-457` reads only **stored** rows of the `forecast_targets` parameter (default `discharge`, `qc_passed`), with no source filter. For Nepal that is the manual-converted `manual_import` series. There is no corrected-automatic option, and a correction applied only at read time never reaches training. |
| Conversion call sites | Real conversions: `services/provisional_discharge.py:125-127` (level plus `offset_m`), `services/rating_derived.py` (~line 126), `services/station_rating.py:148-167` (`derive_discharge`), inverse in `api/forecast_peak_comparison.py:249` (discharge to level, subtracts `offset_m`). Not conversions: `services/rating_delivery.py:144` validates a curve's own first point (curve-internal, exempt); `services/station_promotion.py:191` only reads stored derived rows (consumer; sees corrections after the Stage 2 recompute). |
| Datum in the conversion path | `stations.water_level_datum_masl` appears in none of `rating_conversion.py`, `rating_derived.py`, `provisional_discharge.py` (grep). It is applied at QC and at load (`services/station_observation_load.py`), not at conversion. |
| History versioning | `store/observation_version_store.py` archives overwritten observation values per superseding **rating curve** (`archive_observation_values(observations, superseded_by_curve_id)`, table `observation_versions`). It is keyed on a curve id, so reuse for corrections needs an extension (Stage 2). |
| API and roles | `AccessTokenRole` is consumer / reviewer / admin and GET-only (`types/enums.py:366`, Plan 401 D1). Human accounts exist: OIDC bearer-token identity (`api/human_auth.py::require_human_principal`, issuer and subject in `user_external_identities`) resolves to a `HumanPrincipal` with per-station `StationGrant` rows in `human_station_grants`, whose permission is the code enum `HumanPermission` REVIEW / PUBLISH, mirrored by a DB CHECK (`types/human_auth.py`, `store/human_identity_store.py`, `db/metadata.py:2736-2761`). `users.role` is a separate free label (`forecaster` on creation, CHECK at `db/metadata.py:2714`) that no capability check reads (unverified beyond the store code). Capabilities are not stored as role bundles today. There is no browser sign-in or session: the only human identity path is an OIDC bearer header (`api/human_auth.py`); the dashboard is a mockup. Existing mutations: publish/withdraw (`api/routes/forecast_publication.py:208`, `HumanPermission.PUBLISH`), alert acknowledge (501), and CLI writers with dry run, `--apply`, tenant check and audit (`cli/load_station_observations.py`, `cli/create_station.py`). |
| Audit and tenancy | `AuditEventType` is additive (`types/enums.py:394`, e.g. `RATING_CURVE_STORED`). `enforce_tenant_isolation` and `resolve_run_principal` guard CLI writes. The DHM delivery import locks the tenant row (`tenants.lock_tenant`, `services/dhm_discharge_delivery.py:109`), checks existing rows and refuses collisions (`DeliveryCollisionError`), and is operator-run and file-based (`cli/import_dhm_delivery.py`). |
| Migrations | Alembic, hand-written SQL via `op.execute`, mirrored in `db/metadata.py`. Head is `0102` (`alembic/versions/0102_artifact_serving_config.py`). Live-DB migration is HIGH RISK. |
| Sign-in | No browser login exists and the CHWRR identity provider is unknown, so we build our own sign-in, planned separately in `docs/plans/2026-12-09-local-human-sign-in.md` (DRAFT, not edited here). The backend OIDC bearer check exists (#322; `docs/standards/security.md`, "CHWRR named-human foundation"). Operator CLI actions run as a system actor with the operator handle in audit detail, not a verified person (`cli/hydrologists.py`, security.md). |
| Mockup | `docs/design/admin-dashboard-mockup.html`, tab `align`, shows the target state (discharge panel, sign-in screen), which is wider than Stage 1. |

## Decisions

1. Correct in stage space on the automatic series, never in discharge space.
   Raw readings are never modified; the correction is a visible layer.
2. One list of level-correction records per station. Stored method is only
   `constant` or `linear` (offset plus slope on stage); no quadratic. Typing
   values by hand fills the parameters; it is not a third method.
3. Record fields: station, series (automatic `measured` `water_level`), method,
   parameters, checked stage range (min and max of the paired readings; NULL
   for `surveyed_datum`), `valid_from`, `valid_to` (NULL = open), `basis`
   (`estimated_from_pairs` | `surveyed_datum`), reason, who, when,
   `surveyed_by` and `survey_date` (required for `surveyed_datum`), optional
   `stacks_on_proof_offset` acknowledgement (decision 9), nullable
   `confirmed_by`/`confirmed_at` (decision 14), and the fit period.
4. For `estimated_from_pairs`, outside the checked range the correction holds
   its value at the nearest edge (no slope extrapolation) and the diagnosis
   flags "above checked range". A `surveyed_datum` record has no range and no
   hold-at-edge.
5. Diagnose pairs each manual reading one-to-one with the nearest automatic
   reading inside a window (default plus or minus 30 min; an automatic reading
   is used at most once; ties go to the earliest). Automatic readings must be
   `qc_passed` (or flagged unchecked, M3); manual readings carry no `qc_flag`.
   Fast-change rule: drop a pair when the automatic stage changes by more than
   0.05 m per hour across the window. Median difference for constant;
   Theil-Sen for linear. Minimum support: constant 10 pairs; linear 20 pairs and
   a stage span of 0.5 m, else propose constant and say why (all defaults,
   configurable). Bounds at write: |offset| at most 1.0 m, |slope| at most 0.2,
   and slope > -1 always, so `s + offset + slope*(s - pivot)` stays strictly
   increasing and invertible; the residual is clamped (4 m since M2d; the suggestion keeps 1.0 m) and baselines are
   proof-adjusted. Computed on demand; no background job, refit or drift alarm.
6. Lifecycle is add and end only. A change is end plus add in one transaction.
   Nothing is edited or deleted; there is no `superseded_at`.
7. A change to a past period recomputes stored derived history (Stage 2);
   issued forecasts are not rewritten.
8. Discharge source (Stage 2 setting, stored in Stage 1): manual-converted until
   the overlap suffices, then the corrected automatic series, per station.
   Only a lead hydrologist (Manage) sets it. Rule: every `fetch_observations`
   caller that reads a discharge target uses one helper that excludes the
   non-selected of `manual_import` / `rating_curve_derived` and passes
   `measured` and `component_derived` unchanged; no fallback between the two.
   If manual stage ever enters `observations` (for example manual-converted
   training targets), the reader, cursor and QC items in the Stage 2 checklist
   apply; Stage 1 avoids them by using its own table.
9. Stage frame: the rating sees `raw stage + effective offset`; the effective
   offset is 0 for an owner-assumed same-zero reference and the proof's
   `offset_m` otherwise (`services/rating_derived.py:130`,
   `services/provisional_discharge.py:125`, `api/forecast_peak_comparison.py:246`;
   migration 0095 does the same). Fitting, range and application use that
   frame, so a record is the residual after the effective offset. If the
   effective offset is not 0, saving a correction needs the explicit
   `stacks_on_proof_offset` acknowledgement.
10. `surveyed_datum` records do not duplicate Plan 403's
    `stations.water_level_datum_masl` (QC and loaders, not in the conversion
    path). A `surveyed_datum` record is a time-limited constant shift of the
    automatic series onto the manual gauge's reference; they never feed each other.
11. Leakage (fit and score on one overlap): the record stores its fit period;
    skill and hindcast flagging is a non-goal and a named follow-up.
12. No record means no behaviour change. In Stage 1 nothing applies a record.
12b. The diagnosis shows discharge as well as stage, through the rating curve
    valid at each timestamp; gaps are reported, not guessed.
13. Roles (owner decision). Code checks capabilities, never role names; roles
    are named capability bundles held in config or the database. MVP: Hydrologist
    (consultants included) = View + Review + Correct data (owner decision
    2026-12-15). Lead hydrologist = Hydrologist + Publish ("Manage" dropped as a bundle 2026-12-16; ending any
    correction belongs to the Administrator). Administrator = Administer (users,
    tokens, stations, imports, deployment), no forecast decisions. Grants are per
    station; logins are per person. PUBLISH does not imply Correct data.
14. A correction is effective when the lead accepts the preview; no second
    person in the MVP, but the record carries nullable `confirmed_by` so one
    can be added later. Records store who and why and are ended, never edited.
    Surveyed-datum, linear and offsets above 0.5 m are preview warnings.
15. Activation (Stage 2): a station's corrections are inert until a lead
    activates it; see the Stage 2 checklist for the cutover conditions.

## Stage 1 (READY): diagnose and record, no live effect

Each milestone merges alone, with the full suite and the independent review
AGENTS.md requires. Version rule: the PR advances the `RELEASE_TARGET` patch at
most once (docs/standards/cicd.md, temporary development rule). Stage 1 exit: M0, M1 and M3 merged, suite green, independent reviews done, and
the offline pilot-file check of M3 reviewed by the owner. Stage 2 cannot start
before Stage 1 is merged and its design is reviewed.

### M0. Manual stage import into its own table (operator-run, file-based)

Scope: a CLI like `cli/import_dhm_delivery.py`: dry run by default, `--apply`,
tenant check, one audit row (its `_audit_import` pattern), a station-keyed advisory lock, a
`delivery_id`. It stores manual stage in a NEW table `manual_stage_readings`
(station_id, timestamp UTC, `stage_m`, delivery_id and source file, imported_by,
imported_at, optional `qc_flag`, `superseded_at`; one CURRENT row per station
and timestamp), read only by the diagnose endpoint. It is not in
`observations`: Stage 1 writes nothing to `observations`, the polling cursor,
QC or forecast code, and M3 only READS automatic readings. M0 owns this table,
its migration, grants and exclusions. The importer
applies no stage transformation: each file declares its stage reference. Replay: re-running a delivery already
imported, including one whose rows were later superseded, is a no-op judged
against that delivery's own history, never a conflict against the current row.
The import must NOT take the tenant advisory lock (`lock_tenant`): it would
block live native capture commits (`store/native_capture_store.py:222`). A
station-keyed lock distinct from the tenant lock is used, so live capture is
unaffected (it never touches this table or that key). Sanity checks instead of QC: parse errors rejected; stage
inside a plausible range for the station's rating; a later delivery with a
different value for an existing timestamp is rejected unless the operator passes
an explicit `--supersede`, which keeps the old row marked superseded; the
diagnosis pairs only current rows. The GHT-to-rating datum is an import gate recorded per
station as "assumed same, confirm" (owner believes identical). M0 needs its own
local-clock-time to UTC conversion: `adapters/nepal_local_day.py` has only
day-start and date helpers (it uses `Asia/Kathmandu` historical civil time), so
the importer converts `HH:MM` through the same zone, tested with a historical
date and a midnight case.

Access: the table and the diagnosis are restricted DHM data. Only an operator
command writes it (tenant-checked, audited). The
bootstrap grants `sapphire_api` and `sapphire_worker` blanket SELECT except a
named exclusion list (`docker/bootstrap-roles.sql:556-575`), and the admin table
browser lists every non-protected table (`api/routes/tables.py:48`,
`_PROTECTED_INPUT_TABLES`). M0 adds `manual_stage_readings` to BOTH exclusions;
`sapphire_api` then gets one explicit named SELECT used only by the diagnose
path (M3), behind `require_principal` (`api/security.py:169`) for scoped
reviewer and admin tokens. There is no human login in Stage 1 and no exposure
through consumer routes (`api_stations.py:399` excludes delivery ids from
`observations`, which this table is not in). `sapphire_operator` grants on the table go inside the `operator_guard_ok` block
(`bootstrap-roles.sql:1124-1132`): INSERT, a column-scoped UPDATE for
superseding, and SELECT; `tests/integration/db/test_operator_grant_matrix.py` is
extended. Test in M0: the worker role and the table browser cannot read it.

Input structure (samples; no data values or paths recorded). Manual stage:
`GHT_<station>.txt`: line 1 "Staff Gauge Readings of Station: <id> in m",
year lines, rows `dd/Mon/yyyy,HH:MM,stage_m`, three a day (08:00, 12:00, 16:00)
Nepal local time, about 50,000 lines for a long record. `RT_<id>.txt` rating
tables are another import; `DFL_<id>.txt` is NOT imported (see Risks). Automatic sensor: `10 MIN RLS *.csv`, `dateTime (UTC),value (m)`; the date format differs
between files (`2024-01-01 00:00:00` vs `13/09/2024 7:05`) and rows can be
unsorted, so the importer takes an explicit date format per file and sorts.
`Corrected_Gauge_Height_m` in DHM's `hourly_discharge.csv` is DHM's internal
correction for the manual gauges (method unknown): a separate DHM product,
never the automatic series (question 2).

Tests: the table is the only place manual stage lands (no `observations` row);
parse errors, implausible stage, conflicting duplicates, historical-date and
midnight local-to-UTC conversion, per-file date format and sorting, idempotent rerun,
dry run writes nothing, tenant isolation, a replay leaves the current row unchanged, the
worker role and the table browser cannot read it, `--supersede` marks the old row, a conflicting duplicate is rejected.

Exit: a representative timestamped delivery with a declared stage reference;
`GHT_450` and `GHT_280` for 2024 and 2025 imported in dry run and the counts
compared with the files; the exclusion tests pass.

### M0b. CHWRR daily discharge as a read-only reference table (Stage 1, owner approved 2026-12-09)

Owner decision 2026-12-09: CHWRR daily discharge is the training truth, so the
`DFL_<station>.txt` files are loaded into their own table
`reference_daily_discharge` (migration 0105) purely so the M3 diagnose endpoint can
compare converted-from-stage discharge with it. Part of Stage 1 by owner approval.
Not `observations`; training, QC, forecast and polling code never read it (no
worker grant). Protected like `manual_stage_readings`: excluded from the blanket
SELECT and the table browser, `sapphire_api` named SELECT for the M3 diagnose
path only, operator `SELECT, INSERT` with a `chwrr` tenant guard trigger.
Insert-only, one value per station and Nepal civil day; a later delivery that
disagrees is refused (no supersede in M0b). Import CLI
`cli/import_reference_discharge.py`: dry run default, `--apply`, station-keyed lock,
audit row with the file sha256, replay is a no-op, a delivery id is bound to one
file digest. The format was inspected read-only on the delivered files (CRLF, year
lines with trailing blank, decimal station codes, daily dates ascending); the existing
`parse_daily_flow` already parses all 24 delivered DFL files, so it is reused.
Tests: synthetic fixtures only (service, CLI, parser layout, database grants, guard,
read exclusions, constraints, dry run, downgrade refusal).

### M1. Storage, pure apply function, developer CLI (HIGH RISK: live-DB migration)

Scope: table `level_corrections` only (fields of decision 3; `requested_by` free
text) via a new Alembic revision (numbers are assigned at merge: whichever of M0 or M1
merges first takes 0103, the other the next free number) mirrored in
`db/metadata.py`, plus the `stations.discharge_source` and
`level_correction_active` columns (stored, unused in Stage 1). Grants: the CLI
runs as `sapphire_operator`, whose grants sit in the `operator_guard_ok` block
of `docker/bootstrap-roles.sql:1124-1132`, and bootstrap first revokes all its
table privileges, so the block adds INSERT, a column-scoped UPDATE (`valid_to`
and the end fields only) and the SELECT the overlap check needs on
`level_corrections`, plus USAGE on any new sequence; `sapphire_api` gets SELECT.
Tenant isolation and the overlap rule are enforced by the database for the
operator role by an operator-guard-style trigger on `level_corrections`
(bootstrap ~1087-1110 pattern) that checks the station's tenant and rejects
overlapping intervals; the CLI also calls `enforce_tenant_isolation`.
CHECKs: method and basis
values, finite numbers, `valid_to > valid_from`, range present only for
`estimated_from_pairs`, survey fields present for `surveyed_datum`, bounds of
decision 5. Overlap: ALL interval overlaps (closed against open too) are
checked with half-open `[valid_from, valid_to)` boundaries under a
transaction-scoped advisory lock keyed on the station (the operator has no
UPDATE on `stations`, so a row lock is impossible; compare `lock_tenant`,
`tenant_store.py:46`); a partial unique index also keeps one open-ended record
per station and series; no `btree_gist`.
Frozen dataclass `LevelCorrection`; pure `apply_level_correction` returning the
value, record id or None and an above/below-range flag; inverse
`remove_level_correction`; Protocol and `PgLevelCorrectionStore`. A developer
and test CLI (add, end, change as end plus add in one transaction; dry run,
`--apply`) follows `cli/hydrologists.py`: it writes as a system actor with the
operator handle in audit detail and a free-text `requested_by`, which is NOT a
verified person. Per-person audit exists only for the Stage 2 API.

M1 implementation notes (for owner sign-off). (a) The residual is clamped to plus or minus 1 m
(`MAX_RESIDUAL_M`, `types/level_correction.py`); the clamp is not in the DB CHECK, so a record may exceed 1 m
before clamping. (M2c, 2026-12-15: the record limit is now 4 m. Superseded by M2d, migration 0114: the clamp
follows the record limit, 4 m, in Python and SQL; the suggestion keeps its 1 m cap.) (b) Roles other than the operator (superuser, migrator) are guarded only by the partial unique
index (one open record per station), not by the overlap trigger. (c) An end (`valid_to`) in the past is accepted in
Stage 1; M2 must define its effect. (d) `stacks_on_proof_offset` is record-only in Stage 1: enforcing it against the
rating-reference offset belongs to Stage 2 (M2/M4a, decision 9). (e) The table is excluded from the blanket
SELECT and the table browser like `manual_stage_readings` (free-text names and reasons).

Tests: constant, linear, edge holding, validity boundaries, apply/remove round
trip, bounds, no-record identity; the trigger rejects overlap and cross-tenant
writes on the PostGIS container; the CLI writes an audit row.

Exit: suite green; migration up and down on a staging dump copy; the operator
can add and end a record and the API role can read it, on a bootstrapped database.

### M3. Diagnose endpoint, read-only (needs M0)

Scope: `GET /api/v1/stations/{id}/level-correction/diagnosis?from=&to=&window=`
with station scope and tenant isolation like `api/routes/api_stations.py`;
reviewer and admin tokens only. It is the only reader of `manual_stage_readings`
(access test here: a consumer token and an out-of-scope token get nothing). Stage block: pairs, pairs dropped and why, median,
spread, Theil-Sen, the proposed record (decision 5, with the reason when linear
is not proposed), the share of recent automatic readings above the checked
range, the pair period. Discharge preview, computed on the fly through the
rating curve valid at each timestamp, with the exact curve and feed binding
resolved; missing bindings and expired curves are reported as gaps, never
guessed: discharge
from the automatic series raw and corrected, and from the manual readings with
the same rating, plus an effect table at low, median and high stage in m3/s and
percent. It is a preview: nothing is stored and no forecast changes. The request is
bounded: a maximum window and a cap on pairs, and Theil-Sen runs on at most
2,000 pairs chosen by deterministic subsampling (exact Theil-Sen over 50,000
pairs is about 1.25e9 slopes).

Tests: one-to-one pairing, fast-change drop, minimum-support rules, median and
Theil-Sen on synthetic data with a known offset, "too few pairs", 404 out of
scope, rating valid at each timestamp, gap reporting, window and pair caps,
subsampling determinism, effect table on a known curve.

M3 implementation notes (decisions the plan did not fix). (a) Route
`api/routes/api_level_correction.py`, REVIEW class; not in the map OpenAPI contract
(map routes only), pinned in the route-matrix test. (b) Defaults: window 90 days
ending now, at most 400 days; pairing window 30 min (5-120); caps 200,000 automatic
and 50,000 manual readings (422). (c) Candidates: constant always (10+ pairs), linear
when supported; linear is recommended only when its residual MAD is strictly below
0.8 times the constant's; a candidate beyond the bounds (|offset| 1.0, |slope| 0.2) is
reported and not previewed. The checked range is the min and max automatic stage of the
pairs; the pivot is the median pair stage. (d) CHWRR comparison: per Nepal civil day,
only days complete inside the window; manual day mean needs 2 readings, automatic day
mean needs 20 of 24 local hours; a day whose readings use two curves is excluded;
stage outside the rating table is excluded (the converter clamps); tolerance 3 percent
(the owner's measured agreement band), the differing days listed capped at 50. Series:
manual, automatic raw, automatic corrected (the recommended candidate, in memory).
(e) The feed-to-curve binding lives in restricted evidence tables that `sapphire_api`
cannot read and this milestone adds no grant, so the preview treats stage as stored
(offset 0) and reports `binding_not_read` in `gaps`; exact curve ids and versions are
reported per section. (e2) Review fixes: provisional flags and `assumptions` in the schema; the request writes
no data but the token stamp (its row lock lasts until the request ends, so the analysis
has a 20 s statement timeout); a candidate-pair cap of 2,000,000; the delivery ledger table
`reference_discharge_deliveries` in migration 0105. (f) Admin tokens are global, so an admin sees any tenant's station,
as on the other routes.

Automatic inputs: documented onboarding leaves captures at RAW status
(`docs/operations/nepal-provisional-observation-mappings.md:54`), and the staging
database does not hold the automatic history, so a rating import supplies
neither QC-passed overlap nor feed-to-curve bindings. The endpoint reads
`measured` `water_level`, accepts `qc_passed` readings or RAW readings flagged
as unchecked, and reports "no automatic readings" and "no binding" as explicit
gaps; live ingestion and QC are not changed.

Exit, two parts: (a) the pure pairing, fit and preview functions are tested
offline on the real pilot files for stations 450 and 280 (2024-2025 automatic
10-minute series, GHT manual files, RT tables) as LOCAL-ONLY fixtures that are
never committed (restricted DHM data), plus small synthetic fixtures committed
in the repo; (b) the endpoint is tested on synthetic database fixtures, with a
contract test. A staging run on real data is a follow-up that needs the
automatic history loaded.

## Stage 2 (NOT ready): apply in live paths

Needs its own design review and an owner-commissioned high-risk review before it
can be READY. Milestones, to be specified in that design:
- **M2** apply the correction in live forecast, derive, provisional and inverse
  paths (HIGH RISK: scientific behaviour, replaces a live SQL function).
- **M4a** write, activate and `discharge_source` routes for a named-human
  principal with the Correct-data capability, plus the grant migration
  (HIGH RISK: authorization). It depends on `docs/plans/2026-12-09-local-human-sign-in.md`
  (M4b); the sign-in plan's M1 and M2 are on the critical path for lead
  self-service, and M4a is built and tested with a test principal meanwhile.
- **M5** history recompute and the training-source switch.
- **M6** (later) single operational reading corrections under the same
  capability, a separate audited layer.

### Must be resolved in the Stage 2 design

M2 call sites and evidence
- Enumerate every level-to-discharge and inverse site by grep; corrected:
  `services/rating_derived.py`, `provisional_discharge.py:125-127`,
  `station_rating.py:148-167`, `api/forecast_peak_comparison.py:249`. Exempt:
  `rating_delivery.py:144`, `rated_threshold_codec.py:80`,
  `import_dhm_delivery.py:337`, `station_rating.py:126,175,180`,
  `station_promotion.py:191`, `rating_derived_store.py:630`,
  `skill/rated_thresholds.py:88,92` (thresholds sit on the manual reference).
- Offline conversion `station_rating.py:154` uses the raw level; align it with the
  live proof frame first.
- Capture guard `alembic/versions/0080:285` rejects extra keys under `source`:
  put correction lineage in a new top-level evidence key or replace the guard;
  trigger-insert test; also `0085:210`.
- Replace `forecast_rating_input_history` (0095) keeping SECURITY DEFINER,
  `search_path` and REVOKE/GRANT (0095:591-606); lineage field optional (absent =
  0); freeze the applied correction in fingerprinted evidence; test a pre-M2
  frozen row, both history readers and a correction crossing a table endpoint.
- Protected provisional writer (`provisional_discharge_store.py:87`,
  `0073_reference_basis.py:390`): apply the correction or document the exemption.
- Frozen inverse state at issuance, including peak-time validity boundaries
  (`forecast_peak_comparison.py:282`); inverse path clamp: say how the clamped
  residual is inverted.
- Expired curves: selector `rating_derived.py:40` ignores `valid_to`; define gap
  handling and which curve-bound proof supplies the offset.

Activation and cutover
- Activation can interrupt live forecasts: a dry run leaves corrected
  fingerprints unpersisted and correcting approved legacy samples changes the
  required digest. Persist and verify corrected evidence before activation,
  refuse activation otherwise, and define how legacy samples stay available.
- Candidate preview before activation; routes are capability-checked and audited.

Source selection, readers and training
- `discharge_source` default for stations holding both `manual_import` and
  derived rows; default for existing stations is the source they read now; a
  switch is refused until a recompute has completed.
- Reader verdicts: `forecast_lab/db_sources.py` and `nepal_onboarding.py`
  exempt; `station_readiness.py:374` and `calculated_station_onboarding.py` use
  the helper or `source=MEASURED`; discharge callers by the rule of decision 8
  (`training_data.py:450`, `hindcast.py:654,975`, `compute_skills.py:141,431`,
  `compare_nepal_persistence.py:179`, `onboarding.py:261,794,873,920`,
  `observation_alert_checker.py:53`, `track_assembly.py:325,381`,
  `operational_inputs.py:1342,1467,1580`); a test that no reader mixes sources.
- Stale training targets: a recompute older than a correction change; live
  reconciliation writes a separate table; readiness tied to current corrections
  and coverage; how new observations reach training; gate M4a's source switch
  until M5.
- The pilot's manual training target is unverified (`import_dhm_delivery.py:347`
  copies delivered daily discharge): identify the accepted stored manual target
  or add the producing step.

Recompute (M5)
- Historical curve per interval (the derive CLI uses one curve per window,
  `load_station_observations.py:650-716`); retire rows a correction now skips.
- Archive: `uq_observation_versions_obs_curve` (`db/metadata.py:774`) collides on
  repeated corrections; add the correction id, keep legacy dedup while NULL,
  keep parent rows; ending a record also triggers recompute.

If manual stage ever enters `observations` (needed only then, for example
manual-converted training targets)
- Polling cursor is source-blind (`flows/ingest_observations.py:1771`,
  `store/observation_store.py:1048`); QC groups by station and parameter
  (`services/qc.py:445`); native QC recovery cap and fingerprint
  (`observation_store.py:592`); forecast targets and freshness
  (`operational_inputs.py:1342`); training (`training_data.py:450`); onboarding
  baselines (`onboarding.py:873`); consumer API routes.
- Native-level readers pass `source=MEASURED`; fix `fetch_observations_batch`
  (`observation_store.py:1060`) and `tools/observation_coverage_summary.py:96`;
  manual rows need a manual-cadence QC rule to reach `qc_passed`.
- The raw upsert overwrites only on a repeat of the same `delivery_id`, otherwise
  it silently skips (`observation_store.py:375-420`); compare keys and values.

Grants and roles (M4a)
- Replace `ck_human_station_grants_permission` (`db/metadata.py:2761`), the CLI
  and the 0062 trigger (`0062_human_identity.py:133`) together; preserve existing
  grants; do not silently map existing publishers to the lead role; extend
  `HumanPermission` and `HumanPrincipal.allows` to capabilities.

## Risks and non-goals

- A wrong correction silently shifts every forecast (Stage 2). A datum error looks like an offset, and coverage at
  high stage limits the correction; warnings cannot detect either.
- GHT and RT datums are believed identical, but rating tables may contain errors;
  a bad table shows as a stage-dependent discharge bias that stage alone cannot show.
- Hindsight: a correction fitted on an overlap makes skill on that period
  optimistic; the record stores its fit period, flagging is a follow-up.
- Training truth (owner, 2026-12-09): CHWRR discharge is the truth we train on.
  Discharge converted from water level through the rating tables is a
  comparison and gap-filler only and never overrides a CHWRR value. Measured on
  2024-2025 pilot files (read in memory, nothing stored): station 280 agrees
  fully; station 450 agrees within 3% on 76% of days and runs 3-10% higher on
  19%, so the two series are not interchangeable. Consequence: the M3
  discharge comparison against CHWRR daily discharge is wanted, read-only, and
  `discharge_source` must record which series a model trained on. Owner approved
  (2026-12-09) loading CHWRR daily flow as a read-only reference table (own table,
  not `observations`, never eligible for training reads by accident); it is a
  new Stage 1 import (M0b) feeding the M3 comparison.
- DFL reference (approved 2026-12-09, built as M0b): the existing DHM import writes
  `discharge`/`manual_import`, eligible for training (`import_dhm_delivery.py:369`),
  so the daily-flow reference goes in its own table like manual stage, not
  `observations` (whose API accepts arbitrary parameter names,
  `api_stations.py:380`).
- Non-goals: automating manual data delivery, second-person confirmation,
  quadratic fixes, correction in discharge space, automatic refitting, drift
  alarms, skill flagging, correcting the manual series, changing rating tables,
  rewriting issued forecasts.

## Open questions for the owner

1. Accounts: one login per person, grants per station; no shared logins. The
   identity design is in the sign-in plan.
2. `Corrected_Gauge_Height_m` is DHM's internal correction, method unknown.
   Recommendation: treat it as a separate DHM product, never the automatic
   series; ask DHM how it is made before Stage 2.
3. Surveyed datum also updates the gauge zero? No, only if the sensor moved.
4. Pairing window and fast-change limit: recommend 30 min and 0.05 m/h.
5. Swiss stations: later; start with one Nepal station.

## Escalations for the owner

1. (Resolved 2026-12-09: approved and built as M0b, comparison only.)

## Mockup

The mockup shows the target state (including Stage 2); Stage 1 delivers the
import, the stored record and the diagnosis.
