---
status: DRAFT
created: 2026-12-19
parent: docs/plans/2026-12-10-level-correction-stage2.md
related: docs/plans/2026-12-09-level-correction-alignment.md, docs/plans/2026-12-12-level-correction-time-linear.md, docs/plans/2026-12-09-local-human-sign-in.md
scope: Chain from automatic gauge level to a corrected, labelled FORECAST WATER LEVEL on the sensor scale, plus display-only threshold comparison. MVP, no alerting, no change to model training.
---

# Level correction: the full chain, forecast water level and thresholds

Plan status: DRAFT. Implementation agents must not start. Only the orchestrator sets READY after an independent review.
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

CHWRR sees a water-level forecast next to the discharge forecast. With no confirmed correction, every existing output stays exactly as today.

## Plain-language summary (for the hydrologist)

- The sensor and the staff gauge can differ by a few centimetres, and the difference can change with stage or drift with time. A "correction" says by how much. The rating table belongs to the staff gauge, so the sensor level is corrected first, then rated.
- The models forecast discharge, trained on the manual (CHWRR) discharge. We do not change that. We only make the live input resemble it more closely.
- To show a level forecast we run the table backwards and then take the correction off again, so the level is on the same scale as the sensor and the thresholds.
- Only corrections that a second step has CONFIRMED are used. Today there is no confirm step; this plan adds one.
- A correction without an end date stays in force until a newer one is added. A forecast uses the correction and the rating table that were in force when it was issued, for its whole length, and says which ones (correction id, table version).
- Above the top of the rating table the level is still shown, with a very prominent "EXTRAPOLATED" label, up to a stated limit. Beyond the limit no level is shown (discharge only).
- Where the paired readings that the correction was worked out from do not reach (a high stage), the result says "above the paired range".
- Alerts stay off. Thresholds are shown for information and labelled "not for warning decisions".
- No confirmed correction, no table, or an unconfirmed correction: the value is shown uncorrected and says so.

## Facts checked on main (file:line)

| Topic | Fact |
|---|---|
| No live correction | `correction` is an optional argument defaulting to None at `services/rating_derived.py:112,187`, `services/provisional_discharge.py:49,70,132`, `services/station_rating.py:157,172`, `store/provisional_discharge_store.py:50,100`. No caller passes one. `api/forecast_peak_comparison.py:219` also defaults to None and its reader (`:366-:391`) never passes one. |
| Station switches unused | `stations.level_correction_active` (default false) and `discharge_source` (CHECK `manual_converted`/`corrected_automatic`) exist (`db/metadata.py:349-364`). Nothing in `src/` reads either (grep). |
| Worker cannot read corrections | `docker/bootstrap-roles.sql` grants SELECT on `level_corrections` to operator (`:1270`), correction writer (`:1380`) and api (`:1414`) only. The worker has none. |
| Direction of a record | It maps the AUTOMATIC level onto the rating-table (manual) frame: `types/level_correction.py:1-6`, `apply_level_correction` `:447`. Frame stage = raw + effective offset (0 if owner-assumed same zero, else the proof's `offset_m`): `services/rating_derived.py:178-188`. |
| Methods | `constant`, `linear` (in stage, pivot, checked range) and `linear_time` (drift between `offset_m` and `offset_end_m`, needs an end date, no stage range): `types/level_correction.py:23,104-128`. Residual is clamped to 4 m (`:32,100`). Half-open validity `covers` `:230`. |
| Inverse exists | `remove_level_correction` (`:470-491`): 80-step bisection, valid for every method because corrected = stage + clamped residual with slope above -1 is strictly increasing in stage. Used in one place, the peak comparison (`api/forecast_peak_comparison.py:249-275`), which subtracts the effective offset last and so returns a level on the SENSOR scale. |
| Inverse needs the instant | For `linear_time` the residual is only defined inside the record's period and raises outside it (`:78-84`). |
| Stage range flag | `RangeFlag` WITHIN/ABOVE/BELOW comes from `range_min_m/range_max_m` (`:88-98`). Required for estimated and `linear` records (`:196-203`). `linear_time` and surveyed constants have NO range, so "above the paired range" cannot be flagged for them today. |
| Rating forward | `RatingConverter.convert` clamps at the table ends (`services/rating_conversion.py:117-149`). The live path uses `convert_provisional_level` (`:200-226`), which extrapolates linearly along the end segment with NO distance bound, LINEAR tables only, and adds the warning `extrapolated_above/below` (`rating_derived.py:195-198`). |
| Rating inverse | `RatingConverter.inverse` (`:151-182`): exact inside the table, BELOW/ABOVE with no level outside it, AMBIGUOUS on a discharge plateau (tied discharges). |
| Daily discharge | Derived discharge is rated per reading (`rating_derived.py:195`), stored, and the daily value is the arithmetic mean of the per-reading discharges (`services/rating_inputs.py:~437-441`, `math.fsum(q/len)`). With a native grid the whole day must be present or the day is dropped (`:~425-432`). |
| Forecast stores discharge | Nepal models forecast discharge. Rows carry parameter, units and valid time. `_bind_rating_curve` binds the curve at issue (`flows/run_forecast_cycle.py:539-572`) but skips provisional-rating forecasts (`:556`), which is the Nepal case. |
| Existing level display | `peak_water_level_comparison` on the forecast detail (`api/routes/api_forecasts.py:184,236`) converts only the remaining PEAKS, uses the curve named in the deployment config (not the table at issue), and the clock "now". It stays as it is. |
| Thresholds | `station_thresholds`: parameter `discharge` or `water_level`, no scale column (`types/domain.py:77-84`). The existing exceedance display uses discharge thresholds only, strictly greater-than (`api/forecast_probabilities.py:76-120`). |
| Alerts | Forecast alerts are in memory on raw model output, STANDARD cycle only, behind `enable_forecast_alerts` (`flows/run_forecast_cycle.py:5656-5675`). The provisional cycle never alerts (`:252,2864`). |
| One record at a time | The store refuses a new record that overlaps another of the station (`store/level_correction_store.py:98-117`). So an open-ended record BLOCKS adding a newer one until someone ends it by hand. The owner rule "applies until a newer one is added" is not what the write side does today. |
| Confirmation | `confirmed_by/confirmed_at` exist (nullable, set together, `types/level_correction.py:223`). No route sets them. The alignment plan lists second-person confirmation as a non-goal. |
| Pairing | `level_corrections.rating_curve_id` records the table active when the record was added (server-set, migration 0113); only displayed. Apply never compares it. |
| Migrations | Latest is `0114`. |

### What the analysis got wrong or missed (re-checked)

1. The live extrapolation is described as "bounded" in the project notes (above the table top by 1.0 m, below 0.5 x bottom discharge). It is NOT bounded in code: `convert_provisional_level` has no limit, and no bound constant exists anywhere in `src/`. This plan puts the bound on the NEW inverse only (golden test forbids changing the forward numbers) and lists the forward path as a finding.
2. The analysis said the peak path uses "the curve bound at issue". It uses the curve named in deployment config and "now" for validity. Not the table at issue.
3. The analysis said `apply_level_correction` "raises if two cover an instant" is a resolver gap. In practice the write side never lets two overlap; the real gap is the reverse: an open-ended record prevents adding a newer one.
4. The analysis asked for "which direction" as an open question; the owner has since decided (sensor scale), and the existing inverse already does that.
5. Not in the analysis: "above the paired range" cannot be flagged for time-linear or surveyed records (no stage range stored).
6. `docs/workflow.md` is referenced by `AGENTS.md` but is missing.
7. Line numbers marked `~` in the report were re-read; the alert block is `run_forecast_cycle.py:5656-5675` (the report had the right numbers), the rating bind is `:539-572`.

## Reconciliation with the Stage 2 plan

| Stage 2 milestone | This plan |
|---|---|
| M6a (evidence, guards, seam) | Merged. Unchanged. This plan relies on it. |
| M6b (apply in live paths behind activation, worker reader) | NARROWED and REPLACED by M4 below (worker reader, activation gate, wiring, table-mismatch warning), plus M2 (confirm) which M6b assumed. The "route the frozen record into the peak inverse" item is replaced by the new read-time chain (M5); the old peak comparison is left as is. |
| M6c (training source) | SHELVED. Training stays on the manual/CHWRR discharge. |
| M6d (recompute, archive key) | SHELVED. See "What would reopen M6c and M6d". |
| M2-write, M2c, M2d | Merged, unchanged. M2 below adds one confirm route and one rule to the same write side. |

Owner answer 5 in the Stage 2 plan ("every drift needs an end date") stays: a `linear_time` record always has an end date and is NOT held after it ends (see Open question 4).

## Design decisions

### D1. Where the level forecast lives

| | A. Compute in the forecast cycle, store the level rows | B. Store a small frozen "level context" at issue; derive the level at read time from the stored discharge |
|---|---|---|
| Storage | New forecast rows (parameter `water_level`) per member/quantile and lead | One small row per forecast: correction (frozen, with offset frame), table id and content hash, table version, effective offset, paired-range top, extrapolation limits, status |
| Cycle change | Large: per member, per lead, inside the cycle, in both STANDARD and provisional paths; derived levels would pass through forecast QC datum rules (`services/qc_datum.py`) | Small: resolve and write one row |
| A later fix to the extrapolation rule or labels | Old rows keep the old answer unless backfilled (that is M6d-like work) | Applies to old forecasts on the next read, because the evidence is frozen, not the result |
| Reproducible | Yes, by storing | Yes, by freezing the inputs; same pure function |
| Risk to existing forecasts | Higher: new rows next to model output | Lower: additive row, nothing existing changes |

Recommendation: B. Only quantiles are shown, so only quantiles need converting; members are not converted. The frozen context lives in ONE new table `forecast_level_context` (forecast id primary key), written by the worker in the same transaction as the forecast, read by the API. It is a new table, not a new column in the forecast evidence, so evidence fingerprints and the evidence backup job are untouched. No row (older forecasts, cycle off) means "no level context": the level is derived uncorrected from today's table if one exists and labelled so, or not shown.

### D2. Which correction, which table

- Correction: the CONFIRMED record that covers the issue instant (open-ended records cover everything after their start until ended). Held for the whole forecast, evaluated at the issue instant for every lead time (so a `linear_time` record uses its value at issue, and no lead time falls outside its period). If none: uncorrected.
- Table: the table in force at issue (`fetch_curve_at(station, issue)`). Label: table id, version, valid dates. Never switches mid-forecast.
- Step 1 for the model INPUT (derived discharge from past sensor readings) uses the record covering each reading's own time, as the existing seam already does. Only the forecast-length display uses the issue-time record.

### D3. Is the threshold comparison equivalent to converting back?

Recommended method: convert each station's sensor-scale threshold FORWARD once per forecast (add effective offset, apply the issue-time correction, rate with the issue-time table) giving a discharge-equivalent threshold, then compare the stored discharge ensemble with it. Level forecasts are for display only.

Equivalence: let g be "frame stage to corrected stage at the issue instant". g is strictly increasing for every method (slope above -1, clamped residual), and is the same for every lead because D2 fixes the instant. The level route says the sensor level exceeds threshold T when rating-inverse(Q) is above g(T + offset). The forward route says Q is above rating(g(T + offset)). These are the same statement wherever the rating is strictly increasing, for constant, stage-linear and time-linear records alike. Quantiles carry through the inverse unchanged because every step is monotone, so a level quantile is the level of the discharge quantile.

Where they DIFFER (and the plan states the choice for each):
- Discharge plateau in the table (tied discharges): the inverse is ambiguous; the forward route is not. The forward route wins.
- Outside the table: the inverse is limited by the extrapolation limit, the forward route extends the end segment without limit today. Beyond the limit the level is not shown; the discharge comparison still is, labelled extrapolated.
- Equality: the existing display uses strictly greater-than; kept.
- Float noise below 1e-12 m around a stage-linear pivot (known M6a follow-up (a)): ignored for display.
Both the level threshold (converted) and the stored discharge threshold are kept; when they disagree about exceedance the display says so.

### D4. Extrapolation rule for the new inverse (stated bound)

Above the table top: extend the top segment (linear, as the forward path), shown only up to top stage + 1.0 m. Below: down to 0.5 x the bottom discharge. Both limits are constants in one place, with the label "EXTRAPOLATED" and the amount over the table top. Beyond them: no level; discharge shown with "beyond extrapolation limit". Reason (owner note 2026-09-20): validated at +0.1 m (about 0%) and +1.0 m (about 4% under); worse beyond; true uncertainty 25% to a factor of two. Bound only the new inverse; do not change the forward path.

### D5. Per-station activation

`level_correction_active` (existing, default false) gates everything, per station: the worker reader returns a record only for stations with it true, and the API level context uses the same flag recorded at issue. `discharge_source` is NOT used; it stays `manual_converted` (training source) and only the shelved M6c would ever set `corrected_automatic`. Setting the flag is a lead action (CLI with dry run, audit; see M8), and it is refused unless a confirmed record exists and the station has a table and a reference.

### D6. Who may confirm (one configurable line)

Deployment setting `level_correction.confirm_rule` with values `other_correct_holder` (default recommendation) or `any_correct_holder`. Confirm needs the existing Correct-data capability; `other_correct_holder` also refuses the person who saved it. Changing the answer is a config change, not a migration.

## Milestones (small PRs, in order)

Risk key: HIGH = touches SECURITY DEFINER functions, grants, migrations, the forecast cycle, or evidence fingerprints. HIGH needs independent Claude AND Codex patch reviews (Stage 2 protected-change convention) and owner PR approval. Others need one independent reviewer with relevant expertise. All PRs bump the patch version and update the affected docs (security standard for grants, operations notes for the new labels).

### M1. Pure core, no wiring (size M, risk medium)

New module `services/level_chain.py` (pure, no I/O, clock injected):
- `correction_in_force(records, at)`: confirmed records only, covers `at`; one or none.
- `forecast_level(discharge, curve, correction, effective_offset_m, at, limits)` returning level on the sensor scale, status (`in_range`, `extrapolated_above`, `extrapolated_below`, `beyond_limit`, `ambiguous`, `uncorrected`), amount above the table top, and `above_paired_range`.
- `threshold_to_discharge(threshold_level, curve, correction, effective_offset_m, at)` (forward route of D3).
- Inverse for every method: `remove_level_correction` already does the work; M1 adds tests only, and fixes a bug if the tests find one.

Files: new module and tests (`tests/unit/test_level_chain.py`). No existing file changes.
Tests: round trip `forecast_level(rate(correct(x))) = x` to 1e-9 m for constant, stage-linear (inside and outside the checked range, at the clamp, negative slope above -1) and time-linear (start, middle, end); property tests (hypothesis) of strict monotonicity of g; forward-vs-level threshold equivalence on random records and tables (exceedance identical except on plateaus, which are asserted as the documented exception); extrapolation limits at exactly top+1.0 m and 0.5 x bottom; ambiguous plateau; `above_paired_range` for stage methods; unconfirmed record is ignored; no record gives `uncorrected`.
Exit gates: unit tests, ruff, pyright; reviewer reads the D3 argument against the code.

### M2. Confirm step and "until a newer one" rule (size M, risk HIGH: migration, grant, protected table)

- Migration (next number after 0114): the correction-writer role may update `confirmed_by`/`confirmed_at` (today it may only set the end columns); `docker/bootstrap-roles.sql` re-narrows after restore; guard trigger admits only that column pair, only from null, only if the rule in D6 holds is enforced in the route (database refuses overwriting or un-confirming).
- Route `POST /api/v1/stations/{id}/level-corrections/{record_id}/confirm`, same sign-in and writer-login gates as add/end, audited like them; the rule from D6.
- Adding a record auto-ends an open-ended predecessor at the new record's `valid_from` in the same transaction (audited; `ended_by` = the adding person, reason "superseded by <id>"). A new record starting at or before the predecessor's start is refused as today. Already-captured derived rows are not rewritten (recompute is shelved), so a backdated record affects only observations not yet captured.
- Reads: list and detail show confirmed state and who.
Tests: confirm by author refused under `other_correct_holder`, allowed under `any_correct_holder`; a caller without Correct-data gets 403; double confirm refused; writes off gives 404; adding a record ends the open predecessor and the intervals do not overlap; migration up and down on a dump copy; grant allowlist test updated; existing level-correction tests unchanged.
Exit gates: full suite, integration tests with the PostGIS container, role/grant test, both patch reviews.

### M3. Paired range for every method (size S, risk HIGH: migration on a protected table)

Nullable `paired_max_stage_m` on `level_corrections`. For `constant`/`linear` estimated records it is read as `range_max_m` (no new input). For `linear_time` and surveyed records the writer may enter it (optional); absent means "range not recorded" and the result says "paired range unknown" (never "within range"). Write route, preview and detail show it. NOT added to the frozen evidence record (that would change the 11/12-field validator `level_correction_validate` and so a SECURITY DEFINER function); the API reads it from the table as of issue.
Tests: stored and shown; absent yields "unknown"; migration up/down; evidence and fingerprints byte-identical for existing records.
Exit gates as M2. May run in parallel with M2 if the two migrations are numbered at merge.

### M4. Worker reader, activation gate, wiring (size L, risk HIGH: grants, forecast cycle, derived-discharge fingerprints)

Narrowed M6b.
- Narrow reader: a SECURITY DEFINER function (preferred over a table grant, so reasons and names never reach the worker) returning only the numeric fields of the CONFIRMED record covering an instant for a station whose `level_correction_active` is true. EXECUTE to the worker only; entry in the restricted-reader allowlist test naming the one module that calls it; `search_path` fixed; re-narrowed by `bootstrap-roles.sql`.
- Wire the record into the derive sites (`rating_derived.py`, `provisional_discharge.py` and its protected writer, `station_rating.py`) at the call sites that today pass nothing. The seam already freezes the record into evidence.
- Table-mismatch warning: when the record's `rating_curve_id` differs from the table used for the reading, add the warning `correction_worked_out_against_other_table` to the sample warnings and the API label. It warns; it never blocks.
- Cycle writes `forecast_level_context` (new migration: table, worker INSERT only, api SELECT only) with correction, table, offset, paired top, limits. Rows exist for every operational forecast of an active station, with status `uncorrected` where there is none.
- Verification (extra check 1): a test that the daily input equals the mean of per-reading discharges, with an explicit non-linear table, and differs from rating(mean level). Result of the check on main: the code rates each reading and then averages, which is the right order; no fix needed. If the test ever fails, the daily aggregation is changed (small) in this PR.
Tests: GOLDEN: with no confirmed record (and with the flag off), derived rows, fingerprints, forecast discharge and evidence are byte-identical to before at every classified conversion site (the Stage 2 classifier test stays green); with a confirmed record each site equals apply-then-rate; unconfirmed record ignored; worker can call only the reader; inactive station ignored; mismatch warning; the extra `forecast_level_context` row does not change any existing table.
Exit gates: full suite, golden, grant tests, migration up/down on a dump copy, both patch reviews; M6a follow-up (c) (lock the curve during the check) decided here.

### M5. Level forecast at read time (size M, risk medium: API only, no migration)

New response block `level_forecast` on the forecast detail: per valid time and quantile, the sensor-scale level, status, and labels: `uncorrected`, `above_paired_range`, `extrapolated` (with metres above the table top), `beyond_extrapolation_limit`, `ambiguous_plateau`, plus `correction_id`, `rating_table_id`, `rating_table_version`, `rating_table_valid_from/to`, `correction_held_from_issue_time`, and a one-line "not for warning decisions". Computed from the stored discharge quantiles and the frozen context, never from "now". Without a context row: uncorrected level from the table at issue if any, else the block is `unavailable` with the reason. Old `peak_water_level_comparison` is untouched.
Tests: golden (no confirmed correction gives the same discharge and the old fields byte-identical; block present and labelled `uncorrected`); reproducibility (the same forecast read before and after the correction is ended or a newer table appears gives the same level); each label; extrapolated above top and beyond limit; non-constant methods end to end.
Exit gates: API contract file regenerated and committed, full suite, one independent review.

### M6. Threshold comparison, display only (size S, risk medium)

Add to the forecast detail: for each station threshold, the threshold on both scales (sensor level, discharge-equivalent via D3), the discharge exceedance probability as today, the level-route exceedance for the displayed quantiles, and a `thresholds_disagree` flag when the stored discharge threshold and the converted level threshold differ in exceedance. Always carries "not for warning decisions". Alerts code, `enable_forecast_alerts` and the observation alert checker are not touched. Observed levels stay raw sensor level.
Tests: golden (existing exceedance output unchanged); conversion equals M1; disagreement flag; no threshold gives nothing; alert checker tests untouched and green.
Exit gates: full suite, one independent review.

### M7. Dashboard (size M, risk low)

Forecast view shows discharge and level together. Labels as badges: `UNCORRECTED` (grey), `ABOVE PAIRED RANGE` (amber), `EXTRAPOLATED +0.4 m above table top` (large red banner over the affected level points, dotted line style, also in the table view), `BEYOND LIMIT` (level omitted, text says why), table version and correction id in the caption. Thresholds drawn on the sensor scale with the "not for warning decisions" note. Uses the M5/M6 fields only.
Tests: template tests for each label; extrapolated is visible in text and not by colour alone; screenshot check on a fixture.
Exit gates: UI tests, one independent review (hydrologist reads the labels).

### M8. Activation, rollout, rollback (size S, risk HIGH: sets the flag that changes forecasts)

CLI `activate-level-correction` (dry run default, `--apply`, audit, tenant check) sets `level_correction_active`; refuses unless a confirmed record exists, the table and reference resolve, and the 1 m caution has been seen; `--deactivate` restores today's behaviour exactly. Runbook page for the hydrologist: how to check the preview, confirm, activate, deactivate.
Tests: refused without confirmed record; deactivate then derived output equals golden.
Exit gates: full suite; rehearsal on the staging host with one station before any other.

## Rollout order and rollback

1. M1 (nothing visible). 2. M2, M3 (confirm and range stored; no effect on forecasts). 3. M4 deployed with every station off: outputs identical, new context rows written as `uncorrected`. 4. M5, M6, M7: levels appear, uncorrected, labelled. 5. M8: one station on staging, a hydrologist confirms one record and activates; compare the next two cycles against the previous ones. 6. Further stations one at a time.

Rollback: per station, deactivate (M8); inputs return to today's numbers from the next reconcile. Already-stored derived rows keep their frozen values (they carry the record id). Whole feature: leave all flags false; the context table and new fields are additive and can stay. A migration downgrade is available for M2/M3/M4 but is not needed for rollback.

Transition caution (a real effect, not a guess): derived discharge is stored per reading when captured. Turning a station on changes only readings captured afterwards, so the model's look-back window will mix uncorrected old days and corrected new days for the first days. The offset is centimetres, so the step is small, but it exists. MVP choice: accept and label (`mixed_correction_window` warning in the context row) rather than build the shelved recompute. See Open question 3.

## What stays out (non-goals)

- Alerting from forecasts, any change to alert code or `enable_forecast_alerts`, observation alerts (they stay on the raw sensor level, which already is the threshold scale).
- M6c (training source) and M6d (recompute, archive key): SHELVED.
- Second-person confirmation workflows beyond the one configurable rule.
- Putting level rows into the forecast tables, forecast QC of levels, converting individual ensemble members.
- Changing the forward (level to discharge) extrapolation: it stays unbounded as today and is reported as a finding.
- Per-lead-time correction changes inside one forecast.

### What would reopen M6c and M6d

M6c (train on corrected automatic discharge) and M6d (recompute history when a correction changes) reopen only if (a) CHWRR cannot supply manual discharge for a station (so the only training series is the calculated one), or (b) the measured gap between the corrected live input and the manual series stays larger than the model's own error for a full season, or (c) the owner wants forecasts to be consistent with a corrected archive. Until then the aim is only that the corrected live input approaches what the models were trained on. M2 and M4 do not close that door (records, ids and evidence are kept).

## Risks

1. Silent shift of every input discharge when a station is switched on (HIGH). Mitigated by: per-station switch, confirm step, preview, golden test, mixed-window label, one-station rehearsal.
2. Grants and SECURITY DEFINER changes (M2, M3, M4). Mitigated by: a reader that returns numbers only, allowlist test, both reviews, bootstrap re-narrowing.
3. A wrong large offset shifts discharge strongly. The 1 m caution and 4 m limit exist; confirm adds a second pair of eyes.
4. Extrapolated flood levels look authoritative. Mitigated by: limit, banner, no level beyond it, "not for warning decisions".
5. Training and live input stay slightly different (training is manual, input is corrected automatic). Intended; measured, not hidden.
6. The old peak comparison and the new level block could show different numbers. Documented; peak comparison is opt-in and carries its own label.
7. Rating table changes after a correction was worked out: warned, not blocked.
8. Missing `docs/workflow.md` means the review rules in this plan are quoted from `AGENTS.md`.

## Open questions for the owner

1. Who confirms a correction? Recommendation: a lead hydrologist other than the person who saved it. The system has no "lead" role today, only the Correct-data capability, so the first version enforces "another person with Correct data" and one setting can relax it to "anyone with Correct data" if the team is too small. A true lead role can be added later.
2. After a time-linear correction reaches its end date and no newer one exists, should the last value be held, or should the forecast show "uncorrected, correction expired"? Recommendation: uncorrected and labelled, so a drift never extends beyond the last gauge visit (owner answer 5); the hydrologist adds the next one.
3. When a station is switched on, accept a mixed look-back window for the first days (old days uncorrected, new days corrected), or ask for a small bounded re-calculation of the look-back window at switch-on? Recommendation: accept and label for the MVP; reopen if forecasts jump at switch-on.
4. The extrapolation limit for levels above the table top: +1.0 m (and 0.5 x bottom discharge below). Recommendation: keep these, from the earlier check against delivered tables. Please confirm, because beyond +1.0 m no level is shown at all.
5. The rating tables' live conversion currently extends above the top without any limit. Should that also be limited (this changes today's input numbers, so it is outside this plan)? Recommendation: yes, as its own small plan after the MVP test.
6. For stations where the correction records no paired range (time-linear, surveyed), is "paired range unknown" an acceptable label? Recommendation: yes, and ask the hydrologist to enter the highest paired stage when known.
7. A backdated correction (starting before today) only affects readings not yet captured, because recompute is shelved. Acceptable? Recommendation: yes for the MVP.
8. The old peak comparison (opt-in) and the new level forecast: retire the old one later? Recommendation: leave it for now, retire once CHWRR has used the new block.
