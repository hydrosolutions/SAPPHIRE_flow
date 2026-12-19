---
status: READY
ready_scope: M1 (pure level-chain core) and Phase 1: M2-lite (confirmed_now on add/change, no migration), M5-lite (read-time level block, precondition: the Nepal lookup rule), M6-lite (thresholds on both scales, display only), M7 (dashboard labels). Independently reviewed (six rounds, last at ac043bb3d on 2026-12-19) and trimmed to display-first for the MVP (owner decision 2026-12-19). Phase 2 (full M2, M3a-c, M4, M8, frozen thresholds) is DEFERRED and NOT READY.
created: 2026-12-19
parent: docs/plans/2026-12-10-level-correction-stage2.md
related: docs/plans/2026-12-09-level-correction-alignment.md, docs/plans/2026-12-12-level-correction-time-linear.md, docs/plans/2026-12-09-local-human-sign-in.md
scope: Chain from automatic gauge level to a corrected, labelled FORECAST WATER LEVEL on the sensor scale, plus display-only threshold comparison. MVP, no alerting, no change to model training.
---

# Level correction: the full chain, forecast water level and thresholds

Plan status: READY for M1 and Phase 1 (see `ready_scope`). Implementation agents may build those milestones and nothing in the Phase 2 appendix.
Facts were checked on `origin/main` at `9c9db539b` (2026-12-19). The analyst report in the scratchpad was the map; every line number below was re-read.
Note: `AGENTS.md` cites `docs/workflow.md`, which does not exist in the tree. The review rules used here are those in `AGENTS.md` and the Stage 2 plan's "protected change" convention.

## Goal

For each operational station, produce this chain, with each step labelled and never silent:

1. Take the automatic sensor level and apply the confirmed offset correction that was in force (this puts it on the manual-gauge frame the rating tables use).
2. Rating table: level to discharge.
3. Models forecast discharge (unchanged).
4. Rating table (the one in force at issue time): forecast discharge back to level.
5. Remove the correction again (exact inverse of step 1), landing back on the AUTOMATIC SENSOR scale.
6. Compare with the warning and danger thresholds, which are on the sensor scale. Display only.

Phase 1 (build first) shows steps 4 and 6 only on the sensor scale WITHOUT steps 1 and 5, because the model input does not use the correction yet (see Phase 1, "The honest catch"); the full chain is Phase 2.

The partner agency sees a water-level forecast next to the discharge forecast. With no confirmed correction, every existing output stays exactly as today.

## Plain-language summary (for the hydrologist)

- Phase 1 (build first): show a water-level forecast next to the discharge forecast, on the sensor scale, honestly labelled "model input not corrected yet", because today the model input does not use the correction. The confirmed correction is shown as information. Phase 2 (deferred) corrects the input and removes the correction on the return trip.

- The sensor and the staff gauge can differ by a few centimetres, and the difference can change with stage or drift with time. A "correction" says by how much. The rating table belongs to the staff gauge, so the sensor level is corrected first, then rated.
- The models forecast discharge, trained on the manual (agency) discharge. We do not change that. We only make the live input resemble it more closely.
- Phase 2: to show a level forecast we run the table backwards and then take the correction off again, so the level is on the same scale as the sensor and the thresholds. Phase 1: the table is run backwards and only the fixed gauge offset is taken off, because the correction is not in the model input yet; the correction is information only.
- Only CONFIRMED corrections count. Phase 1: a record is confirmed when it is saved with `confirmed_now` (the person who saves it, logged); Phase 2 adds a separate second-person confirm step.
- A correction without an end date stays in force until a newer one is added. Phase 2: a forecast uses the correction and the rating table that were in force when it was issued, for its whole length, and says which ones. Phase 1: the table valid at issue is shown with its version, the correction in force at issue is shown as information.
- Above the top of the rating table the level is still shown, with a very prominent "EXTRAPOLATED" label, up to a stated limit. Beyond the limit no level is shown (discharge only).
- Where the paired readings that the correction was worked out from do not reach (a high stage), the result says "above the paired range".
- Alerts stay off. Thresholds are shown for information and labelled "not for warning decisions".
- No confirmed correction, no table, or an unconfirmed correction: the value is shown uncorrected and says so. In Phase 1 every level says "model input not corrected yet" and is on the sensor scale up to the size of the correction: on days where the model input is the partner agency's manual discharge (it takes precedence over the sensor-derived one) the discharge sits about the correction size lower.

## Facts checked on main (file:line)

| Topic | Fact |
|---|---|
| No live correction | `correction` is an optional argument defaulting to None at `services/rating_derived.py:112,187`, `services/provisional_discharge.py:49,70,132`, `services/station_rating.py:157,172`, `store/provisional_discharge_store.py:50,100`. No caller passes one. `api/forecast_peak_comparison.py:219` also defaults to None and its reader (`:366-:391`) never passes one. |
| Station switches unused | `stations.level_correction_active` (default false) and `discharge_source` (CHECK `manual_converted`/`corrected_automatic`) exist (`db/metadata.py:349-364`). Nothing in `src/` reads either (grep). |
| Worker cannot read corrections | `docker/bootstrap-roles.sql` grants SELECT on `level_corrections` to operator (`:1270`), correction writer (`:1380`) and api (`:1414`) only. The worker has none. |
| Direction of a record | It maps the AUTOMATIC level onto the rating-table (manual) frame: `types/level_correction.py:1-6`, `apply_level_correction` `:447`. Frame stage = raw + effective offset (0 if owner-assumed same zero, else the proof's `offset_m`): `services/rating_derived.py:178-188`. |
| Methods | `constant`, `linear` (in stage, pivot, checked range) and `linear_time` (drift between `offset_m` and `offset_end_m`, needs an end date, no stage range): `types/level_correction.py:23,104-128`. Residual is clamped to 4 m (`:32,100`). Half-open validity `covers` `:230`. |
| Inverse exists | `remove_level_correction` (`:470-491`): 80-step bisection, valid for every method because corrected = stage + clamped residual with slope above -1 is strictly increasing in stage. Used in one place, the peak comparison (`api/forecast_peak_comparison.py:249-275`), which subtracts the effective offset last and so returns a level on the SENSOR scale. |
| Inverse outside a period | `apply` of a `linear_time` residual raises outside its period (`:78-84`), but `remove_level_correction` first filters by `covers` and returns its input UNCHANGED when the instant is outside (`:476-481`): silently uncorrected. Callers must check `covers`. Slope is capped at 0.2 in size (`MAX_SLOPE`). |
| Stage range flag | `RangeFlag` WITHIN/ABOVE/BELOW comes from `range_min_m/range_max_m` (`:88-98`). Required for estimated and `linear` records (`:201-206`). `linear_time` and surveyed constants have NO range, so "above the paired range" cannot be flagged for them today. |
| Rating forward | `RatingConverter.convert` clamps at the table ends (`services/rating_conversion.py:117-149`). The live path uses `convert_provisional_level` (`:200-226`), which extrapolates linearly along the end segment with NO distance bound, LINEAR tables only, and adds the warning `extrapolated_above/below` (`rating_derived.py:195-198`). |
| Rating inverse | `RatingConverter.inverse` (`:151-182`): exact inside the table, BELOW/ABOVE with no level outside it, AMBIGUOUS on a discharge plateau (tied discharges). |
| Daily discharge | Derived discharge is rated per reading (`rating_derived.py:195`), stored, and the daily value is the arithmetic mean of the per-reading discharges (`services/rating_inputs.py:453-457`, `math.fsum(q/len)`). With a native grid the whole day must be present or the day is dropped (`:446-452`). |
| Forecast stores discharge | Nepal models forecast discharge. Rows carry parameter, units and valid time. `_bind_rating_curve` binds the curve at issue (`flows/run_forecast_cycle.py:539-572`) but skips provisional-rating forecasts (`:556`), which is the Nepal case. |
| Existing level display | `peak_water_level_comparison` on the forecast detail (`api/routes/api_forecasts.py:184,236`) converts only the remaining PEAKS, uses the curve named in the deployment config (not the table at issue), and the clock "now". It stays as it is. |
| Thresholds | `station_thresholds`: parameter `discharge` or `water_level`, no scale column (`types/domain.py:77-84`). The existing exceedance display uses discharge thresholds only, strictly greater-than (`api/forecast_probabilities.py:76-120`). |
| Alerts | Forecast alerts are in memory on raw model output, STANDARD cycle only, behind `enable_forecast_alerts` (`flows/run_forecast_cycle.py:5656-5675`). The provisional cycle never alerts (`:252,2864`). |
| One record at a time | The store refuses a new record that overlaps another (`store/level_correction_store.py:98-117`). A `change` route already exists: it ends the old record where the new one starts and adds the new one in ONE writer transaction under the station lock (`api/routes/api_level_correction_write.py:433-490`). Both `end` and `change` refuse a start or end in the past on purpose (`:399-403`, `:457-461`; `linear_time` excepted on `change`). Today `change` ends the predecessor IMMEDIATELY, which would switch off a confirmed correction while the successor is still a draft. So in the new flow `change` becomes "add draft only" (it no longer ends the predecessor; the end happens at confirm, M2), and its not-in-the-past rule is replaced by the draft-start rule of M2. |
| Confirmation | `confirmed_by/confirmed_at` exist (nullable, set together, `types/level_correction.py:219`). No route sets them. The alignment plan lists second-person confirmation as a non-goal. `requested_by`, `confirmed_by`, `ended_by` hold DISPLAY NAMES (`_person` returns `user.display_name`, `api_level_correction_write.py:134-138`), not user ids; display names are not unique and no author id is stored on the record. The 0112 UPDATE guard refuses every update that is not "end an open record" (`alembic/versions/0112...:47-53`) and hard-codes one tenant code (the partner agency's) (`:65-70`). |
| Forward conversion differs per site | `rating_derived.py:195` extrapolates (`convert_provisional_level`, LINEAR only); `provisional_discharge.py:141-145` uses `RatingConverter.convert` and REJECTS an out-of-range level ("level is outside curve range"); `station_rating.py:183` uses `convert`, clamps and counts below/above. With a correction, an expired or not-yet-valid table becomes a rejected sample (`RatingGapError`) instead of today's warning. |
| Nepal curve choice | The provisional (Nepal) cycle binds no curve (`run_forecast_cycle.py:556`); the derive path uses the curve bound by the reference proof (`provisional_discharge.py:121-128`, `rating_derived.py`), which need not equal the curve valid at issue. |
| Two detail paths | Standard `ForecastDetail` and `ProvisionalForecastDetail` (`api/schemas.py:381`, `api/routes/api_forecasts.py:208-211`, the latter behind `require_provisional_role`). |
| Three overlap rules | The 0112 guard INSERT branch refuses any row whose interval overlaps ANY existing row of the station (`0112:76-92`); `PgLevelCorrectionStore.add` repeats it (`:98-117`); unique index `uq_level_corrections_open` allows one open (`valid_to IS NULL`) row per station (`db/metadata.py:4129`). `store.end` refuses to end a `linear_time` record early. |
| Live derive recomputes | The Nepal live path calls `derive_rating_sample` from `store/rating_derived_store.py` (`:164` in `_select_approved_legacy`, `:901` in `_current`), not from the three service files. `_current` recomputes every reading in the window and matches by fingerprint; a reading with a new fingerprint is unreconciled until reconcile runs, its source is omitted (`rating_inputs.py:152`) and a native-grid day missing any reading is dropped (`rating_inputs.py:446-452`). The curve is chosen per reading (`resolve_rating_selection(schedule, observation.timestamp)`, `:729`). |
| Role to update stations | Operator has INSERT only on `stations` (`bootstrap-roles.sql:1247`); `sapphire_worker` has INSERT, UPDATE (`:690`). |
| Table browser | Every app table not in `_PROTECTED_INPUT_TABLES` is auto-listed (`api/routes/tables.py:30`); per-forecast tables are filtered to `data_use = standard` by name (`:80-93`), and an unknown table falls through to no filter. |
| Frozen thresholds | Thresholds are frozen into forecast evidence at issue (`_bind_rating_curve` / `with_thresholds`, `run_forecast_cycle.py:539-551`). |
| Pairing | `level_corrections.rating_curve_id` records the table active when the record was added (server-set, migration 0113); only displayed. Apply never compares it. |
| Migrations | Latest is `0114`. |

### What the analysis got wrong or missed (re-checked)

1. The live extrapolation is described as "bounded" in the project notes (above the table top by 1.0 m, below 0.5 x bottom discharge). It is NOT bounded in code: `convert_provisional_level` has no limit, and no bound constant exists anywhere in `src/`. This plan puts the bound on the NEW inverse only (golden test forbids changing the forward numbers) and lists the forward path as a finding.
2. The analysis said the peak path uses "the curve bound at issue". It uses the curve named in deployment config and "now" for validity. Not the table at issue.
3. The analysis said `apply_level_correction` "raises if two cover an instant" is a resolver gap. The write side never lets two overlap, and a `change` route already ends the old record and adds the new one. (Draft 1 of this plan wrongly said nothing did; the independent review caught it.) The real subtlety is that only CONFIRMED records apply (see M2).
4. The analysis asked for "which direction" as an open question; the owner has since decided (sensor scale), and the existing inverse already does that.
5. Not in the analysis: "above the paired range" cannot be flagged for time-linear or surveyed records (no stage range stored).
6. The review also found, and this revision folds in: names not ids for the confirm rule; the 0112 guard; inconsistent context-row rules; curve actually used on the Nepal path; per-site forward conversion; daily-mean labelling; extrapolation spec gaps; reader hardening. `docs/workflow.md` is referenced by `AGENTS.md` but is missing.
7. Line numbers marked `~` in the report were re-read; the alert block is `run_forecast_cycle.py:5656-5675` (the report had the right numbers), the rating bind is `:539-572`.

## Reconciliation with the Stage 2 plan

| Stage 2 milestone | This plan |
|---|---|
| M6a (evidence, guards, seam) | Merged. Unchanged. This plan relies on it. |
| M6b (apply in live paths behind activation, worker reader) | NARROWED and REPLACED by M3 below (worker reader, activation gate, wiring, table-mismatch warning) and M4 (level context row), plus M2 (confirm, user ids) which M6b assumed. The "route the frozen record into the peak inverse" item is replaced by the new read-time chain (M5); the old peak comparison is left as is. |
| M6c (training source) | SHELVED. Training stays on the manual agency discharge. |
| M6d (recompute, archive key) | SHELVED. See "What would reopen M6c and M6d". |
| M2-write, M2c, M2d | Merged, unchanged. M2 below adds one confirm route and one rule to the same write side. |

Owner answer 5 in the Stage 2 plan ("every drift needs an end date") stays: a `linear_time` record always has an end date and is NOT held after it ends (see Open question 2).

## Design decisions

Phase 1 note (owner decision 2026-12-19): D1 (frozen context row), D2 (correction frozen at issue), D5 (activation, context row) and D6 (confirm rule on user ids) describe Phase 2. Phase 1 derives the level at read time from the table valid at the issue timestamp and does not apply the correction (see "The honest catch"). D3 and D4 apply to both phases.

### D1. Where the level forecast lives

| | A. Compute in the forecast cycle, store the level rows | B. Store a small frozen "level context" at issue; derive the level at read time from the stored discharge |
|---|---|---|
| Storage | New forecast rows (parameter `water_level`) per member/quantile and lead | One small row per forecast: correction (frozen, with offset frame), table id and content hash, table version, effective offset, paired-range top, extrapolation limits, status |
| Cycle change | Large: per member, per lead, inside the cycle, in both STANDARD and provisional paths; derived levels would pass through forecast QC datum rules (`services/qc_datum.py`) | Small: resolve and write one row |
| A later fix to the extrapolation rule or labels | Old rows keep the old answer unless backfilled (that is M6d-like work) | Applies to old forecasts on the next read, because the evidence is frozen, not the result |
| Reproducible | Yes, by storing | Yes, by freezing the inputs; same pure function |
| Risk to existing forecasts | Higher: new rows next to model output | Lower: additive row, nothing existing changes |

Recommendation: B. Only quantiles are shown, so only quantiles need converting; members are not converted. The frozen context lives in ONE new table `forecast_level_context` (forecast id primary key), written by the worker in the same transaction as the forecast, read by the API. It is a new table, not a new column in the forecast evidence, so evidence fingerprints and the evidence backup job are untouched. No row (forecasts issued before this feature) means no level block; see D5.

### D2. Which correction, which table

- Correction: the CONFIRMED record that covers the issue instant, with `confirmed_at <= issue` (an open-ended record covers everything from its start until the successor is confirmed). Held for the whole forecast and evaluated at the issue instant for every lead. Every caller checks `covers` first (`remove_level_correction` silently returns its input outside a period). If none: uncorrected.
- Table (owner decision: the table in force at ISSUE time, for the whole forecast): resolve the rating selection AT THE ISSUE INSTANT with the same function the derive path uses (`resolve_rating_selection(schedule, issue)`) on the Nepal path, and `fetch_curve_at(issue)` on the standard path. Freeze that id, version and hash in the context row. The Nepal derive path picks a curve per past reading, so the inputs may have used older tables; the level display does not follow them. A table that is expired at issue gives `LevelStatus.table_expired` (`rating_gap_at`), not a level.
- Step 1 for the model INPUT uses the record covering each reading's own time (existing seam).
- For an active station an expired or not-yet-valid table makes a corrected reading a rejected sample (`RatingGapError`) instead of today's warning.

### D3. Is the threshold comparison equivalent to converting back?

Recommended method: convert each station's sensor-scale threshold FORWARD once per forecast (add effective offset, apply the issue-time correction, rate with the table of D2) giving a discharge-equivalent threshold, then compare the stored discharge ensemble with it. The forward function used is the PROVISIONAL one (`convert_provisional_level`, the one that feeds the model inputs on the Nepal path), with its extrapolation labelled; the clamping and rejecting variants in `provisional_discharge.py` and `station_rating.py` are not used for display. Level forecasts are for display only.

Equivalence: let g be "frame stage to corrected stage at the issue instant". g is strictly increasing for every method (slope in [-0.2, 0.2], clamped residual) and is the same for every lead (D2). The level route says the sensor level exceeds T when rating-inverse(Q) is above g(T + offset). The forward route says Q is above rating(g(T + offset)). Identical wherever the rating is strictly increasing, for constant, stage-linear and time-linear records. The reviewer checked this numerically with the real functions (10 cases, 0 mismatches; round-trip error about 1e-15 m). Quantiles carry through because every step is monotone.

Where they DIFFER: discharge plateaus (inverse ambiguous, forward route wins); outside the table (inverse limited by D4, forward unlimited and labelled); the strict greater-than convention (kept); sub-1e-12 m noise at a stage-linear pivot (ignored). Forward threshold conversion raises for a negative extrapolated discharge and for LOG_LINEAR tables; M1 maps both to `threshold_not_convertible` (shown as such, never an exception). Which governs when the stored discharge threshold and the converted level threshold disagree: the display shows both and flags the disagreement; neither is declared authoritative (Open question 13).

Daily means (Open question 8): the models forecast DAILY discharge. The inverse of a daily mean discharge is "the level equivalent of the daily mean discharge", not the daily mean level, and sensor thresholds are instantaneous, so the display understates peaks. Every level value and the dashboard carry that label.

### D4. Extrapolation rule for the new inverse (stated bound)

All bounds are in the RATING-FRAME (corrected) stage, before the correction is removed and the offset subtracted, because that is the axis of the table.
- Above: only if the top segment is rising (q1 > q0). Extend it linearly, shown up to top stage + the configured limit (default 50 m of stage for now, owner decision 2026-12-19; the partner agency sets it per river later). A plateau on the top segment, or any non-rising end segment, gives `beyond_limit` (no division by zero).
- Below: only if the bottom segment is rising and the bottom discharge is greater than 0; shown down to a configured fraction of the bottom discharge (default 0.5). Bottom discharge 0 gives `beyond_limit` below the table (the limit would be 0).
- LOG_LINEAR tables: no extrapolation, status `beyond_limit` outside the table (the forward provisional path also refuses them).
- Everything beyond the table is labelled EXTRAPOLATED. Beyond the limit: no level; discharge shown, text "outside the configured range". Constants live in one place. Background (owner note 2026-09-20, kept for the record; the +1.0 m of that note is superseded by the configurable limit): the check against delivered tables was near 0% at +0.1 m and about 4% under at +1.0 m, worse beyond; true uncertainty 25% to a factor of two. Bound the new inverse only; the forward path is unchanged.

### D5. Per-station activation, the context row, and where it is on

`level_correction_active` (existing, default false) gates the correction (reader and context). `discharge_source` is NOT used (stays `manual_converted`). Setting the flag is a lead action (M8).

New `DeploymentConfig` field `level_forecast_mode` (an Enum `LevelForecastMode` with values `off` and `on`, not a bool; default `off`; `DeploymentConfig` is a pydantic model loaded from the runtime TOML profile, `config/deployment.py:139`, with the profile field lists in `config/deployment_profile.py` updated; read by both the worker and the API): Nepal `on`, Swiss `off`. When OFF there is no context row and no `level_forecast` block, so Swiss responses are byte-identical to today. When ON, the cycle writes one `forecast_level_context` row for every forecast of a station that has a rating table or reference, switch on or off (state, correction or none, table at issue, status). A forecast with no row shows no block and the text "level context not recorded"; the read path never substitutes today's table. Member forecasts (stored as members, not quantiles) show "level not available for member forecasts"; Nepal baselines are quantile-based, to be confirmed on staging in M4. The row holds an FK to the table used (RESTRICT), an FK to the forecast with a stated `ON DELETE CASCADE` (so forecast pruning does not break), and is written with `ON CONFLICT DO NOTHING` (retries). It is outside the attested published-forecast proof (`protected_evidence_backup.py`), so the level display is not tamper-evident; acceptable for the MVP.

### D6. Who may confirm (one configurable line)

New `DeploymentConfig` field `level_correction_confirm_rule` (Enum `ConfirmRule`, same loading and profile lists as above, read by the API confirm route; there is no deployment-config table in the database): `two_person` (DEFAULT: a second person confirms and the author cannot confirm their own record) or `one_person` (relaxed; set to `one_person` for the 2027 test phase; the partner agency chooses). The rule is enforced by comparing USER IDS, so M2 adds `requested_by_user_id`, `confirmed_by_user_id` (and `ended_by_user_id`) columns next to the display names. Confirm needs the Correct-data capability. An Administrator may NOT confirm, and an already-ended record may NOT be confirmed (re-enter it); decided 2026-12-19 (former question 10). Legacy rows (NULL user ids) are unconfirmed and inert after M2; under `two_person` a legacy row cannot be confirmed by its (unknown) author, so the simplest rule is: legacy rows are re-entered, not confirmed (Open question 11).

## Phase 1: display-first MVP (build first; owner decision 2026-12-19)

Scope: ONE test station, a read-time water-level block next to the discharge forecast, thresholds on both scales, labels. No migration if it can be avoided (none is needed, see M2-lite). Nothing that exists today changes: no forecast, no derived discharge, no model input, no evidence, no grant. Rollback is one setting.

### The honest catch (read this first)

Today the model INPUT discharge is built from the RAW sensor level plus the station's fixed gauge offset `e` (0 for an owner-assumed same zero, otherwise the proof's `offset_m`): `rating_derived.py:178-195` computes `R(x_sensor + e)` with no correction (`correction` is never passed). The correction is NOT in the input yet. The forecast discharge therefore lives in "sensor level + e through the rating table" space, and the plain way back lands exactly on the sensor scale:

    level_on_sensor_scale = R^-1(Q_forecast) - e          (R = the table valid at issue)

The correction must NOT be removed again on the way back, because it was never put in on the way in. Removing it anyway would shift every displayed level by the correction (a hidden error equal to a few centimetres, more for stage-linear corrections at high stage).

Worked example (linear table: 2.00 m = 100 m3/s, 2.50 m = 160 m3/s; e = 0.05 m; confirmed correction +0.03 m, not in the input):
- Sensor reads 2.10 m. Input today: R(2.10 + 0.05) = R(2.15) = 100 + (0.15/0.50) x 60 = 118 m3/s.
- Model forecasts 130 m3/s. R^-1(130) = 2.00 + (30/60) x 0.50 = 2.25 m. Minus e: 2.20 m on the sensor scale. This is Phase 1's number.
- Wrong (removing a correction that was never added): 2.25 - 0.03 - 0.05 = 2.17 m, 3 cm too low.
- Later full chain (input corrected, Phase 2): input R(2.15 + 0.03) = R(2.18) = 121.6; a consistent forecast of 133.6 gives R^-1 = 2.28; remove the correction: 2.25; minus e: 2.20 m. Same sensor scale, but now the discharge the model saw is the corrected, manual-like one.

So in Phase 1 the confirmed correction does NOT change the displayed level. It is shown as information ("a confirmed correction of +0.03 m is in force and is not yet used for the model input") with its id, and it supplies the "above paired range" information (frame level above the record's checked range top). Every level carries the label MODEL INPUT NOT CORRECTED YET. The correction only starts to matter when Phase 2 corrects the input; then the return trip removes it (M1's `forecast_level` already takes the correction as an argument: Phase 1 passes none, Phase 2 passes the frozen record, so Phase 2 slots in without rework; which forecasts had a corrected input is recorded by the Phase 2 context row, and until that exists every forecast is treated as uncorrected-input).

What Phase 1 does NOT do: apply corrections to model input, enforce a second confirmer, freeze the table or thresholds at issue, or give a tamper-evident level display. The table at issue is looked up at read time from the stored validity dates (label: table id and version; reproducible unless a table is edited retroactively; accepted for the MVP). Where the Nepal reference proof is bound to a different table than the one valid at issue, the level is not shown (discharge only, reason shown), because `e` belongs to the proof's table.

Phase 1 milestones and order: M1 (READY, unchanged, below), M2-lite, M5-lite, M6-lite, M7. First visible result for the partner agency: M1 + M5-lite + M7.

## Milestones (small PRs; Phase 1 first, Phase 2 deferred)

Risk key: HIGH = touches SECURITY DEFINER functions, grants, migrations, the forecast cycle, or evidence fingerprints. Each PR gets one independent reviewer with the relevant expertise; HIGH reviewers must know Postgres roles and grants. The owner approves every PR. Each PR bumps the patch version and updates affected docs (security standard for grants).

### M1. Pure core, no wiring (size M, risk medium)

New `services/level_chain.py` (frozen dataclasses, no I/O, clock injected): `correction_in_force(records, at)` (confirmed only, checks `covers`); `forecast_level(...)` returning the sensor-scale level, a `LevelStatus` Enum (`in_range`, `extrapolated_above`, `extrapolated_below`, `beyond_limit`, `ambiguous_plateau`, `uncorrected`), metres above the table top, and `above_paired_range`; `threshold_to_discharge(...)` (forward route, D3); the D4 spec.
Also maps threshold conversion failures to `threshold_not_convertible` and `LevelStatus.table_expired`.
Tests (`tests/unit/test_level_chain.py`): round trip for constant, stage-linear (slopes +0.2 and -0.2, big offsets into the 4 m clamp, inside and outside the checked range) and time-linear (start, middle, end, and just after the end, which must be reported as uncorrected, never silently identity); hypothesis tests of strict monotonicity of g; forward-versus-level threshold equivalence with plateaus asserted as the documented exception; D4 cases (exactly top + 1.0 m, rising and plateau top segment, bottom discharge 0, LOG_LINEAR); unconfirmed record ignored.
Exit gates: unit tests, ruff, pyright.

Note to M1 (owner decision 2026-12-19, open question 4): the extrapolation limits are PARAMETERS of the level functions, not constants: `above_limit_m` (default 50.0, metres of stage above the table top) and `below_fraction` (default 0.5 of the bottom discharge); tests pass them explicitly (exactly at the limit, just beyond, and the defaults). The words "+1.0 m" in earlier drafts and in the M1 test list are superseded by these parameters. The deployment config fields that carry them are added with M5-lite.

### M2-lite. Confirmed means confirmed_at and confirmed_by are set (size S, risk low-medium, NO migration)

What blocks a later confirm today: the 0112 guard refuses every UPDATE that is not "end an open record" (`0112:47-53`) and the writer's column UPDATE grant is only `valid_to, ended_by, ended_at, end_reason` (`bootstrap-roles.sql:1382`). So an after-the-fact confirm needs a migration (guard text plus a two-column grant): that is Phase 2.
Smaller route that needs none: the INSERT grant on `level_corrections` is whole-row (`:1380`), the INSERT guard branch checks only `ended_at`, tenant, isolation and overlap, and the table check is only `(confirmed_by IS NULL) = (confirmed_at IS NULL)` (0104:170). So the existing add and change routes can write a record ALREADY confirmed. The add route's request model (`AddCorrectionRequest` ONLY, not `CorrectionProposal`, which is `extra=forbid` and feeds the preview, whose digest does not cover this field) gains one field `confirm_mode` (Enum `ConfirmMode`, default `confirmed_now`; a `draft` value is NOT offered in Phase 1: the overlap check refuses a draft next to a confirmed record and there is no later confirm, so a draft would be useless; to withdraw a record, end it and add a new one). `confirmed_now` sets `confirmed_by` = the signed-in person's display name and `confirmed_at` = now at insert. Today's behaviour (a record saved with no confirmation) is the field's absence in old rows only. `change` is left untouched as an endpoint (it still ends the predecessor at once); it shares the add request model, so it accepts the same field and a replacement saved through it is confirmed in the same step ("end old, add new, confirm new").
Readers: a correction counts only when `confirmed_at IS NOT NULL` (and `<= issue time` for a forecast display); all existing records have NULL, so all are inert until re-entered with `confirmed_now`.
Tests: `confirmed_now` writes both columns and the audit row names both people; old records inert; add and change tests unchanged; the preview digest check still passes with the new field (check whether the digest covers the request body).
Exit gates: unit and route tests, full suite, one independent review.

### M5-lite. Level block at read time (size M, risk low-medium: API only, no migration)

Block `level_forecast` on BOTH forecast detail responses (standard `ForecastDetail`, provisional `ProvisionalForecastDetail`; same viewers as the discharge of each). Present only when `level_forecast_mode` (`DeploymentConfig`, Enum `LevelForecastMode` `off`/`on`, default `off`; read by the API; `config/deployment_profile.py` has several field lists to check, not only one: `NEUTRAL_DEFAULT_FIELDS` (`:597`), `_PREVIEW_FIELDS` (`:607`), `_EXPLICIT_AGENCY_FIELDS` (`:663`) and the `model_fields` check (`:1005`); add the field wherever a test requires it) is `on`, the station has a rating table valid at `issued_at` (per the lookup rule below), and a usable binding. Otherwise no block, or `unavailable` with the reason.

Lookup rule (a PRECONDITION to start M5-lite; verify against `api/forecast_peak_comparison.py:~301-345` and `_binding_reason`): the table and the offset do NOT come from the database alone. They come from the matching configured `provisional_ratings` binding (same station, tenant and model). Take the binding's `reference.rating_curve_id` curve with `fetch_curve_by_id` (NOT `fetch_curve_at`, which excludes dated-only curves), check it is valid at the issue timestamp, and take `e` from that binding's reference (0 for an owner-assumed same zero, else its `offset_m`). Ended drift correction policy: `DeploymentConfig` field `level_ended_drift_policy` (Enum `EndedDriftPolicy`: `uncorrected` (default) or `hold_last`; set by the host administrator in the deployment config, an in-app setting is a later step). It applies when the latest time-linear (drift) record of the station has ended and nothing newer is confirmed. In Phase 1 the correction is information only, so the policy changes ONLY the information line and its label, never a level value: `uncorrected` shows "no correction in force; the last drift correction ended on <date>"; `hold_last` shows that ended record with its end value (`offset_end_m`) and the label "last drift value held". M5-lite finds the ended record itself with a plain query on the records it already reads; M1 is not touched for this. (M1 as merged returns no correction once a record's period is over, which is the `uncorrected` behaviour.) Extrapolation limits: `DeploymentConfig` fields `level_extrapolation_above_m` (default 50.0) and `level_extrapolation_below_fraction` (default 0.5), passed to M1, with a per-binding override on the `provisional_ratings` binding (the partner agency decides per river); implemented in PR #859. Anything beyond the table we hold is labelled EXTRAPOLATED; beyond the limit there is no level and the block says "outside the configured range". Show NO level, with a reason, when the binding is ambiguous or missing, when `dated_selection` is set on the binding (the curve then varies per reading, which this path does not model), when the curve is missing or changed or not valid at issue; reuse `_binding_reason` for the scope, future, missing and changed cases. Standard (Swiss) stations have no binding: no block. Per valid time and stored quantile: `level = R^-1(Q) - e` (honest formula above) through M1 with no correction; statuses and labels from M1 (`extrapolated` with metres over the table top and the EXTRAPOLATED banner flag, `beyond_limit`, `ambiguous_plateau`, `uncorrected`); ONE block-level descriptor, stated once per response and NOT repeated per value (owner decision 2026-12-19, former question 8): `basis` (code, e.g. `daily_mean_discharge_equivalent`), `input_correction` (`not_applied_yet`), `scale_note` (sensor scale up to the correction size), `warning_note` (not for warning decisions), the table id, version and validity, the limits used, the extrapolation and drift policies in force. Per-value fields keep only what differs per value: status (including `extrapolated` and metres above the table top, `beyond_limit`, `ambiguous_plateau`), correction state, `above_paired_range`. the confirmed correction in force at issue (id, method, offset, checked range top) as information, and `above_paired_range` when the frame level exceeds that top. Member forecasts say "level not available for member forecasts". The API keeps discharge exactly as it is and only adds the level block when the switch is on (the switch is per deployment, off by default, on for Nepal); which of the two the viewer looks at is a dashboard choice (M7). `peak_water_level_comparison` and every existing field are untouched. The new `level_forecast` field adds a null key to every response even when the mode is off, so the committed API contract file is regenerated in this PR.
Tests: GOLDEN: with the mode `off`, and with it `on`, every existing response field is byte-identical to today (compare serialised responses with the `level_forecast` key removed); block values equal the worked example; both response types and the viewer gate; no table, no reference, expired table, extrapolated, beyond limit, plateau; correction shown but never changes the level; unconfirmed record ignored.
Exit gates: contract file regenerated, full suite, one independent review.

### M6-lite. Thresholds on both scales, display only (size S, risk low)

Using the CURRENT stored thresholds (the existing exceedance display also uses current ones; state the basis in text): a sensor-scale level threshold T is converted forward, `Q_T = R(T + e)` (no correction, consistent with the uncorrected input; equivalent to the level route, with the plateau, outside-table and equality exceptions of D3), and a discharge threshold is shown with its level equivalent. Both scales side by side, exceedance of the displayed quantiles, a visible `thresholds_disagree` flag when the two results disagree (both are always shown; neither governs), `threshold_not_convertible` where M1 says so, "not for warning decisions". Alert code untouched. The old peak comparison stays and is shown side by side with these new thresholds on the forecast page (owner decision 2026-12-19: showing both illustrates the uncertainties of the system); each carries its own basis, and nothing in M6-lite changes or removes the old one.
Also in M6-lite scope (non-blocking items from the PR #859 review, and the not-evaluated state): (a) the level block gains the separate status `paired_range` with values inside, above, `not_evaluated` (PR #859 implements only the `above_paired_range` flag; this follow-up adds the third state, shown for time-linear and surveyed corrections as "paired range not evaluated for this correction type"); (b) when two confirmed corrections overlap, the block shows an explicit note "correction ambiguous" instead of silently showing no correction; (c) a small unit test that builds the level reader from a real `DeploymentConfig` with the mode on, covering the config-to-bindings and limits wiring.
Tests: golden (existing exceedance unchanged); old peak comparison output unchanged; conversion equals M1; disagreement flag; the three items above.
Exit gates: full suite, one independent review.

### M7. Dashboard labels (size S-M, risk low)

The level block is visible to exactly the same people and keys as the discharge of the same response (owner decision 2026-12-19, former question 9; no separate permission, no extra gate in the dashboard). Both forecast views get a viewer control with three choices: water level, discharge, or both (default: both when the level block is present; when the switch is off or the block is absent the control is not shown and the page is exactly as today). The block-level descriptor is rendered ONCE at one location (a single notice at the top of the level section: basis "level equivalent of the daily mean discharge", "model input not corrected yet", sensor scale up to the correction size, not for warning decisions, table version and limits), not as a label on every value. Per-value badges only for what differs: `ABOVE PAIRED RANGE` and `PAIRED RANGE NOT EVALUATED` (neutral, never styled as inside), a "correction ambiguous" note, (amber), `EXTRAPOLATED +0.4 m above table top` (large red banner, dotted line, also as text in the table, not colour alone), `BEYOND LIMIT` (level omitted, reason), correction id in the caption, thresholds on both scales side by side with a visible disagreement flag (neither result governs) and "not for warning decisions".
The forecast page shows two labelled panels side by side: "Old peak comparison (config table, now)" (the existing comparison, unchanged, its own basis) and "New thresholds (table at issue, sensor scale)" (M6-lite), so the two can be compared; no dashboard code removes or hides the old one.
Tests: template tests per label and per view choice (level only, discharge only, both, block absent), fixture screenshot. Exit gates: UI tests, one review (a hydrologist reads the labels).

### Activation (Phase 1, test deployment)

1. Merge M5-lite, M6-lite and M7 (the new level and threshold features are to be ACTIVATED for the test deployment; the goal of this phase is getting to know and evaluating the method, no warnings, alerts stay off).
2. Set `level_forecast_mode` to `on` in the deployment config of the test deployment.
3. Re-enter the confirmed corrections through the normal route (see the runbook note below).
4. Verify one station end to end against the worked-example formula.
5. Rollback: set `level_forecast_mode` off.

### Phase 1 rollout and rollback

Enable `level_forecast_mode` on for one test station's deployment on staging; a hydrologist re-enters one correction with `confirmed_now` and checks the numbers against the worked-example formula by hand. Rollback: set `level_forecast_mode` off (the block disappears; nothing else was changed, nothing to undo).
Runbook note (owner decision 2026-12-19, former question 11): before switching on, list the station's unconfirmed records, re-enter each through the normal add route (it confirms on write), then end the old unconfirmed ones; until re-entered the level block ignores them.

## Phase 2 (DEFERRED, not READY): the full chain with corrected model input

Nothing in this appendix may be built until the owner has seen the Phase 1 display and the trigger named below is met. It is the detailed design from the review rounds, kept so Phase 2 slots in without rework. The Phase 1 text above overrides D1, D2, D5 and D6 and the earlier milestone numbering wherever they differ.

Note for `hold_last` (owner decision 2026-12-19, question 2): when the input is corrected (Phase 2) the held value must be applied on BOTH sides, in the input derivation and in the return trip, or the level is shifted by the held amount. That needs a small follow-up change to `level_chain` (`correction_in_force` taking the policy and returning, for `hold_last`, the latest ended drift record as a held constant at its end value, which `forecast_level` then removes like any correction), and the same held record from the worker reader. It belongs to the Phase 2 milestones that first apply a correction (M3a reader and M3b wiring, with the full M5), not to Phase 1 and not to a reopening of M1.

Triggers that reopen Phase 2: (a) the partner agency confirms that the displayed levels are useful and asks for the model input to use the correction (reopens M3a, M3b, M3c, M4, M8 together); (b) more than one person must confirm, or user-level accountability is wanted (reopens full M2); (c) a published level display must be reproducible after table or threshold edits (reopens M4 and frozen thresholds).

Fix recorded for the deferred reconcile design (second MVP review): the "reconcile needed" audit row written by the confirm route or the M8 command CANNOT be read by the worker (`sapphire_worker` has INSERT only on `audit_log`, `bootstrap-roles.sql:~769`, and the log is append-only with no done marker). Replace it by relying on the ingest flow's rolling `reconciliation_days` window (`flows/ingest_observations.py:~205`, `flows/native_ingest.py:~195`) for corrections that start inside the window, and the explicit backfill path as a runbook step for older starts (a past-start drift correction older than the window). Wherever the text below says "records reconcile needed", read this instead. Turning `change` into "add draft only" breaks existing tests and flows; in Phase 1 `change` is untouched, and it stays untouched until Phase 2 decides.

### M2 (full). Confirm step, user ids, paired range, succession rules: one migration (size M, risk HIGH: migration, protected table, grants)

One migration (next after 0114) so the protected table is touched once:
- Columns `requested_by_user_id`, `confirmed_by_user_id`, `ended_by_user_id` (nullable; legacy rows NULL) and `paired_max_stage_m` (nullable; for `constant`/`linear` estimated read as `range_max_m`; optional for `linear_time` and surveyed; absent shows "not evaluated" (`paired_range: not_evaluated`)). Not added to frozen evidence, so `level_correction_validate`/`apply` are untouched.
- Overlap rules change in all three places that block a draft successor today: the guard INSERT branch and `store.add` check overlap only against CONFIRMED rows; `uq_level_corrections_open` becomes partial on `valid_to IS NULL AND confirmed_at IS NOT NULL`. A new guard branch for the confirm UPDATE checks no overlap with other confirmed rows, under the existing station advisory lock, after the predecessor is ended in the same transaction. The trigger WHEN predicates and function names stay unchanged (the bootstrap check matches them); only the function body is rewritten, and the column GRANTs stay as the second layer.
- Confirm guard: the writer may set `confirmed_by`, `confirmed_at`, `confirmed_by_user_id` only when `OLD.confirmed_at IS NULL AND OLD.ended_at IS NULL`, nothing else changes. The column UPDATE grant on `confirmed_*` goes to `sapphire_correction_writer` ONLY, NOT to the operator (the guard admits both roles with one predicate, so granting the operator would let it confirm).
- Route `POST .../records/{record_id}/confirm` (same sign-in, writer login and audit as `end`/`change`); D6 rule on user ids; a confirmed record cannot be edited (end and replace).
- Succession: adding a draft leaves the confirmed predecessor in force; confirming the successor ends the predecessor at the successor's `valid_from` in the same transaction. Rules: a draft must have a FUTURE start with enough lead for a second person to confirm it (a draft starting "now" could not be confirmed a minute later; the minimum lead is a `DeploymentConfig` field, default 1 hour); confirm is REFUSED once the draft's start has passed (re-add it). This applies to `constant` and `linear` records. For `linear_time` records (drift from the last gauge visit, which normally starts in the PAST) a past start IS ALLOWED (owner decision 2026-12-19): confirming one re-fingerprints recent derived discharge back to its start date, and a day with missing readings can drop out of model input until the reconcile has run, so every confirm of a past-start time-linear record on an active station is followed by a station reconcile. The confirm route cannot run it (the API holds only the correction-writer engine; the reconcile is a worker operation in the observation-ingest flow), so the route only records "reconcile needed" for the station (an audit row) and the worker's next ingest run performs the reconcile (M3b). The first forecast after the confirm may be issued before that reconcile and may lack days; the gap is shown, labelled. The future-start rule and the "confirm refused once the start has passed" rule do not apply to `linear_time`. A successor starting inside a `linear_time` predecessor cannot be confirmed (`store.end` refuses early end).
- Downgrade refuses while unconfirmed or overlapping drafts exist, or any user-id column holds data, and restores the old index and function text.
Tests: author cannot confirm (ids; display name irrelevant); legacy NULL-author row refused; operator login cannot confirm; ended record refused; double confirm refused; draft successor insertable next to a confirmed open record; confirm ends predecessor atomically and refuses overlap; past-start confirm refused for constant and linear, allowed for linear_time and followed by the reconcile request; time-linear predecessor rule; migration up/down on a dump copy; grant and role-bootstrap tests; existing correction tests unchanged.
Exit gates: full suite, integration tests with the PostGIS container, role/grant test, one HIGH review.

### M3a. Worker reader and grants, no wiring (size M, risk HIGH: SECURITY DEFINER, grants)

`level_correction_in_force(station, at_from, at_to, as_of)` SECURITY DEFINER SQL function: owned by the migration role; `SET search_path = pg_catalog, pg_temp`; schema-qualified body; `REVOKE ALL ... FROM PUBLIC`, `GRANT EXECUTE` to `sapphire_worker` only (converge like 0114: grant only if the role exists); same block in `bootstrap-roles.sql`. `confirmed_at <= as_of` AND an EFFECTIVE END that is the stored `valid_to` only when `ended_at <= as_of`, otherwise open (NULL) (point in time: confirming a successor rewrites the predecessor's `valid_to` and `ended_at`, and a recompute with an earlier `as_of` must still see the predecessor as it was, so a later confirmation or end never changes an earlier recompute), `confirmed_at IS NOT NULL`, and `level_correction_active` are WHERE clauses INSIDE the function. It still returns a record confirmed and ended in the future (applies until `valid_to`) and never an unconfirmed one. It returns rows in the frozen shape (numbers only, no reasons or names), which the seam accepts (`level_correction_apply.py:52`); a full `LevelCorrection` cannot be built from them. Range-based, one call per station and window. New restricted-reader allowlist entry (the current test does not cover `level_corrections`). The capture guard validates evidence SHAPE only; it does not decide whether a record may apply.
Tests: unconfirmed, inactive, other-station rows never returned; point-in-time, including: predecessor confirmed and ended by a successor confirmed at time C, read with `as_of` before C returns the predecessor as open and the successor not at all, read after C returns the successor and the predecessor ended; worker can run only this function; role bootstrap restores the grants.
Exit gates: full suite, grant tests, one HIGH review.

### M3b. Live Nepal derive wiring and reconcile (size L, risk HIGH: derived-discharge fingerprints, model inputs)

Bind the correction only on the recompute/write path in `store/rating_derived_store.py` (`_current`, `:901`). `_select_approved_legacy` (`:164`) NEVER receives a correction (it compares to approved legacy fingerprints). `read_stored` and dated-selection reads stay as they are. `station_rating.derive_discharge` (the CLI that loads historical observations, `load_station_observations.py:584`) is NOT wired: it feeds stored rows that training can read, so wiring it would move training data. Mismatch warning `correction_worked_out_against_other_table` (warn, never block). Test (extra check 1): daily input = mean of per-reading rated discharges with a non-linear table; result on main: rate-then-average, correct.
What really happens on switch-on (replaces the earlier wrong claim): every reading in the window at or after the record's `valid_from` gets a new fingerprint, is unreconciled until a reconcile run, its source is omitted, and a native-grid day missing any reading is dropped from model input. So M8 runs a reconcile immediately after activation and before the next cycle; until it has run, the first forecast after activation may lack those days and says so. Constant and stage-linear records start in the future, so confirming them does not re-fingerprint history. Time-linear records may start in the past (owner decision 2026-12-19), so confirming one on an active station DOES re-fingerprint history back to its start and triggers the same reconcile and labelled gap display as activation; M3b makes the ingest run pick up "reconcile needed" stations (recorded by the confirm route and by the M8 command, neither of which runs it themselves), and the first forecast after such a confirm may precede the reconcile, lack some days and says so. After deactivation recompute writes new UNCORRECTED rows.
Tests: GOLDEN over the whole cycle: no confirmed record or switch off, derived rows, fingerprints, discharge, evidence byte-identical; per-site table-edge cases (extrapolate, reject, clamp); with a confirmed record equals apply-then-rate; first-cycle-after-activation behaviour with and without the reconcile; `_select_approved_legacy` and the CLI unchanged.
Exit gates: full suite, golden, one HIGH review; M6a follow-up (c) curve lock decided here.

### M3c. Provisional store wiring (size S, risk HIGH: protected writer)

`provisional_discharge_store` / `provisional_discharge.py` (the path that needs an already-expired newest curve, `provisional_discharge.py:104-107`, a different use). Pass the correction from M3a; golden with `None`; trigger tests as in M6a.
Exit gates: full suite, one HIGH review.

### M4. Level context row written by the cycle (size M, risk HIGH: migration, forecast cycle)

Table and rules as in D5, gated by `level_forecast_mode`. Worker INSERT only (a test shows UPDATE/DELETE refused); API SELECT. Add the table to the per-forecast filter in `tables.py` (`data_use = standard`) or to the protected set, with a test, because the isolation test is parametrised per table name and a new table passes unnoticed and a restricted DHM provisional row would otherwise be browsable. Run the rating-curve delete-guard tests with the RESTRICT FK. Add the table to `test_role_bootstrap` lists. Check the backup exclude FK closure and note the restore rehearsal does not cover it. Confirm `_persist_forecast` can insert in the same transaction; confirm Nepal stores quantiles.
Tests: row exists for on and off stations when enabled, none when disabled; byte-identical evidence and everything else; retry writes once; both cycle paths.
Exit gates: full suite, migration up/down, one HIGH review.

### Full M5 and M6 (after Phase 2)

The Phase 1 level block and threshold display (M5-lite, M6-lite) become the full versions once Phase 2 lands: the block reads the frozen M4 context row (table id and hash, frozen correction, whether the input was corrected, so the return trip removes the correction only for forecasts whose input had it), thresholds come from the evidence frozen at issue, and the block is present only where the context row exists.

### M8. Activation, rollout, rollback (size S, risk HIGH: sets the flag that changes forecasts)

CLI `activate-level-correction` (dry run default, `--apply`, audit, tenant check) runs in this order: dry run, then sets `level_correction_active` as `sapphire_worker` (the only role that can UPDATE `stations`; operator has INSERT only), then records "reconcile needed" for the station; the worker's next ingest run performs the reconcile (a reconcile before the flag would apply nothing, because the M3a reader filters on the flag inside the function; no bypass argument is added). The first forecast after activation may precede the reconcile and lack days; this is accepted by Open question 3 (recommendation: yes, with the gap shown), and the command reports days still missing; refuses unless a confirmed record exists and the table and reference resolve, and the 1 m caution was shown; `--deactivate` restores today's behaviour. Runbook for the hydrologist.
Tests: refused without a confirmed record; deactivate restores golden output. Exit gates: full suite; rehearsal on staging with one station.

### Phase 2 ordered sequence (soft target end of January 2027)

| Step | What | Size | Risk | Needs from the owner |
|---|---|---|---|---|
| 1 | M2 full: confirm after the fact, user ids, succession rules, one migration; rule `two_person` by default, `one_person` for the 2027 test | M | HIGH | Nothing open (decided: former questions 1 and 10) |
| 2 | M3a: worker reader and grants, including the held drift value for `hold_last` | M | HIGH | None new |
| 3 | M3b: live derive wiring (the input correction) and reconcile | L | HIGH | Nothing open (decided: the first forecast after switch-on may lack days until the recalculation finishes, gap shown labelled; former question 3) |
| 4 | M3c: provisional store wiring | S | HIGH | None new |
| 5 | M4: frozen context row (records whether the input was corrected) | M | HIGH | None new |
| 6 | Full M5 and M6 on the context row (the return trip removes the correction only where the input had it; frozen thresholds) | M | medium | None new |
| 7 | M8: activation on one station, then more | S | HIGH | The one open question: which station goes first (recommendation: the station with the most confirmed corrections and a proof-bound table) |
Steps 2 and 1 can run in parallel; 3 needs 2; 5 needs 3 and 4; 6 needs 5; 7 needs all. Each HIGH step gets one independent reviewer who knows database roles and grants. Rollback per step as in the Phase 2 rollout text.

Decided for Phase 2 (owner, 2026-12-19): the default confirm rule is two persons (a second person confirms; the author cannot confirm their own record), relaxable by the deployment setting `level_correction_confirm_rule` (`one_person` | `two_person`), which is `one_person` for the 2027 test phase (a hydrologist with the correction right decides); the partner agency chooses. The first forecast after switch-on may lack some days until the recalculation finishes, with the gap shown labelled. An Administrator may not confirm, and an ended record may not be confirmed (re-enter it).
Still open: which station goes first in M8. Recommendation: the station with the most confirmed corrections and a proof-bound table.

## Phase 2 rollout and rollback (deferred)

1. M2 full. 2. M3a (reader only). 3. M3b and M3c with every station off: outputs identical. 4. M4 with `level_forecast_mode` on in Nepal staging. 5. Full M5, M6. 6. M8: one station on staging; a hydrologist confirms one record, activates; the ingest reconciliation window (or the backfill runbook step) picks up the history; compare the next two cycles. 7. Further stations one at a time.
Rollback: deactivate per station (inputs return to today's numbers after a reconcile; stored derived rows keep their record ids; recompute writes new UNCORRECTED rows). Whole feature: all switches off. Switching on is NOT limited to readings captured afterwards: the window is re-fingerprinted from the record's start, so the reconcile is mandatory.

## Definition of done

The owner's statement (2026-12-19): the work is not complete unless the back-transformation from discharge to water level is complete as well. So this work is DONE only when the back-transformation (forecast discharge to level on the sensor scale, with labels, limits, thresholds and the dashboard) is delivered AND verified end to end on a real test station.
- Phase 1 delivers it with the model input not corrected (M1, M2-lite, M5-lite, M6-lite, M7, the activation list, and one station verified against the worked-example formula).
- The full chain (Phase 2: input corrected, the return trip removes the correction) is tracked as the remaining step. Phase 2 milestones required for "complete" in that sense: M2 full (second-person confirm and succession rules, if the agency wants them), M3a (worker reader, including the held drift value for `hold_last`), M3b (live derive wiring and reconcile = the input correction), M3c (provisional store), M4 (frozen context row, which also records whether the input was corrected), the full M5 and M6 on that context, and M8 (activation). Their triggers are listed at the top of the Phase 2 appendix.
- DECIDED (owner, 2026-12-19): Phase 1 verified end to end on one real test station counts as COMPLETE for the MVP. The full chain (Phase 2) is the tracked remaining step with a SOFT TARGET of end of January 2027 (decided on 2026-12-19).

## Tracked follow-ups (must not be dropped)

1. Bound or label the LIVE level-to-discharge conversion (owner decision 2026-12-19, former question 5). Today `rating_derived.py:195` extrapolates above and below the table without a limit, `provisional_discharge.py:141` rejects out-of-range levels, `station_rating.py:183` clamps. Stub: `docs/plans/2026-12-19-bound-live-level-to-discharge-conversion.md`. Trigger: after the agency has evaluated the Phase 1 display, or earlier if an extrapolated input drives a forecast. It must decide: the agency's behaviour above (and below) the table, and whether the model input gets a label or a bound.
2. The Phase 2 chain (corrected input, return trip removes the correction): SOFT TARGET end of January 2027 (set 2026-12-19). Ordered sequence and what it needs from the owner: see the Phase 2 appendix. Triggers: Definition of done and the Phase 2 appendix.
3. (Closed: question 15 decided, no agency flag needed.)

## What stays out (non-goals)

- Alerting from forecasts, any change to alert code or `enable_forecast_alerts`, observation alerts (they stay on the raw sensor level, which already is the threshold scale).
- M6c (training source) and M6d (recompute, archive key): SHELVED.
- Second-person confirmation workflows beyond the one configurable rule.
- Putting level rows into the forecast tables, forecast QC of levels, converting individual ensemble members, sub-daily levels.
- Changing the forward (level to discharge) extrapolation: it stays unbounded as today and is reported as a finding.
- Per-lead-time correction changes inside one forecast.
- Phase 1 specifically: no correction applied to model input, no migration, no change to the behaviour of the `change` endpoint (it only accepts the same `confirm_mode` field), no second-person rule, no frozen context, no activation switch beyond `level_forecast_mode`, no worker reader.

### What would reopen M6c and M6d

M6c (train on corrected automatic discharge) and M6d (recompute history when a correction changes) reopen only if (a) the agency cannot supply manual discharge for a station (so the only training series is the calculated one), or (b) the measured gap between the corrected live input and the manual series stays larger than the model's own error for a full season, or (c) the owner wants forecasts to be consistent with a corrected archive. Until then the aim is only that the corrected live input approaches what the models were trained on. M2 and M3 do not close that door (records, ids and evidence are kept).

## Risks

1. Silent shift of every input discharge when a station is switched on (HIGH). Mitigated by: per-station switch, confirm step, preview, golden test, mandatory reconcile after activation with the gap shown, one-station rehearsal.
2. Grants, a rewritten SECURITY DEFINER-adjacent guard and a new definer reader (M2, M3, M4). Mitigated by: a reader that returns numbers only, allowlist test, an independent HIGH review, bootstrap re-narrowing.
3. A wrong large offset shifts discharge strongly (Phase 2, when the input is corrected). The 1 m caution and 4 m limit exist; Phase 1 has no second pair of eyes (the saver confirms), Phase 2 adds the other-person rule. In Phase 1 the offset does not change any displayed level.
4. Extrapolated flood levels look authoritative. Mitigated by: limit, banner, no level beyond it, "not for warning decisions".
5. Training and live input stay slightly different (training is manual, input is corrected automatic). Intended; measured, not hidden.
6. The old peak comparison and the new level block could show different numbers. Documented; peak comparison is opt-in and carries its own label.
7. Rating table changes after a correction was worked out: warned, not blocked.
8a. Phase 1: a reader may take the level to be corrected. Mitigated by the label on every value and the worked example in this plan.
8. Missing `docs/workflow.md` means the review rules in this plan are quoted from `AGENTS.md`.

## Decisions already made by the owner and the partner agency (2026-12-19, not reopened)

Thresholds are on the automatic sensor scale; offsets are per station; the partner agency wants non-constant offsets and water-level forecasts shown next to discharge; a correction with no end date applies until a newer one; Phase 2: the forecast uses the correction and the rating table in force at issue, for its whole length (Phase 1 shows the table at issue and the correction as information); only confirmed corrections apply; above the table the level is shown with a very prominent EXTRAPOLATED label; alerts are off and forecasts are not used for alerting; observed levels stay on the raw sensor scale; training stays on the manual agency discharge; constant and stage-linear corrections must start in the future, time-linear (drift) corrections may start in the past and are followed by a reconcile with the gap shown (decided 2026-12-19, former question 7). Levels are shown per deployment behind `level_forecast_mode` (off by default, on for Nepal), and the Nepal viewer can show level, discharge or both (decided 2026-12-19, former question 12). The extrapolation limit above the table is configurable (default 50 m for now, per river later) and below it a configurable fraction of the bottom discharge (default 0.5); all values beyond the table are labelled EXTRAPOLATED (decided 2026-12-19, former question 4). After a drift correction ends with nothing newer, the administrator chooses `uncorrected` (default) or `hold_last` per deployment (decided 2026-12-19, former question 2). The daily-mean basis is stated once per response in a block-level descriptor and once on screen, never per value (decided 2026-12-19, former question 8). Thresholds are shown on both scales with a visible disagreement flag, neither governing (decided 2026-12-19, former question 13). The paired range is shown as "not evaluated for this correction type" for time-linear and surveyed corrections, a separate status distinct from inside and outside (decided 2026-12-19, former question 6). Bounding the live level-to-discharge conversion is a separate later plan and a known limit (decided 2026-12-19, former question 5). Who confirms is for the partner agency to decide (a hydrologist is expected), no second-person rule in Phase 1; the old peak comparison is kept as a reference (decided 2026-12-19, former questions 1 and 14). The old peak comparison and the new thresholds are shown side by side on the forecast page, each labelled with its basis, because showing both illustrates the uncertainties of the system (decided 2026-12-19).

## Open questions for the owner

Phase 2 rule (not a question): a draft successor does NOT end a confirmed predecessor. New in Phase 1 (decision, not a question): the level shown is on the sensor scale, correction not removed, labelled "model input not corrected yet".

1. DECIDED (owner, 2026-12-19): Phase 1 (testing during 2027): one hydrologist with the correction right decides. Phase 2 default is two persons (author cannot confirm own record), relaxable by `level_correction_confirm_rule` (`one_person` | `two_person`), set to `one_person` for the 2027 test phase; the partner agency chooses. Not a question any more.
2. DECIDED (owner, 2026-12-19): after a time-linear correction ends with nothing newer, the administrator configures what is shown: `uncorrected` (default, labelled) or `hold_last` (keep applying the last drift value, labelled "last drift value held"); a host-level deployment setting for now. Not a question any more.
3. DECIDED (owner, 2026-12-19): accepted; the first forecast after switch-on may lack some days until the recalculation finishes, gap shown labelled. Not a question any more.
4. DECIDED (owner, 2026-12-19): the limit above the table is configurable, default 50 m for now, set per river by the partner agency later; below the table a configurable fraction of the bottom discharge (default 0.5); everything beyond the table is labelled EXTRAPOLATED, beyond the limit no level ("outside the configured range"). Not a question any more.
5. DECIDED (owner, 2026-12-19): bounding the live level-to-discharge conversion is a SEPARATE LATER PLAN and a known limit for now; tracked below and in the stub plan `2026-12-19-bound-live-level-to-discharge-conversion.md`. Not a question any more.
6. DECIDED (owner, 2026-12-19): for time-linear (drift) and surveyed corrections the paired range is shown as "not evaluated for this correction type" (not "unknown"); it is its own status value (`paired_range: not_evaluated`), distinct from inside and outside the range, so a viewer never reads it as inside. Not a question any more.
7. DECIDED (owner, 2026-12-19, option A): time-linear (drift) corrections may start in the past, constant and stage-linear must start in the future; confirming a past-start drift correction triggers the reconcile and shows the gap labelled. Not a question any more.
8. DECIDED (owner, 2026-12-19): the level shown is the equivalent of the daily mean discharge. The backend carries no per-value label; the level block has one block-level `basis` descriptor and the frontend states it once at one location. Not a question any more.
9. DECIDED (owner, 2026-12-19): the level block is visible to exactly the same people and keys who see the discharge on that endpoint, in both detail responses; no separate permission. Not a question any more.
10. DECIDED (owner, 2026-12-19): an Administrator may NOT confirm; an ended record may NOT be confirmed (re-enter it). Not a question any more.
11. DECIDED (owner, 2026-12-19): old corrections without a confirmation are NOT bulk-confirmed; they are re-entered through the normal add route (which confirms on write), and the level block ignores them until then. Not a question any more.
12. DECIDED (owner, 2026-12-19): levels are shown per deployment behind the switch `level_forecast_mode` (off by default; on for Nepal). For Nepal the viewer can show water level, discharge, or both. Not a question any more.
13. DECIDED (owner, 2026-12-19): M6-lite shows BOTH threshold results (the level on the sensor scale, and the threshold converted forward to discharge) and flags any disagreement visibly; neither governs; "not for warning decisions"; alerts stay off. Not a question any more.
14. DECIDED (owner, 2026-12-19): keep the old peak comparison for now as a reference (results from it were already shown); do not retire it. Not a question any more.
15. DECIDED (owner, 2026-12-19): no flag from the agency is needed. The system distinguishes only between the official table (what the agency provides or uploads, including any rows it extrapolated itself) and values extrapolated by the system beyond the held table; only the latter are labelled EXTRAPOLATED. Not a question any more.
16. OPEN (the only one): which station goes first in M8 (Phase 2 activation)? Recommendation: the station with the most confirmed corrections and a proof-bound table.
