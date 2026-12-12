---
status: DRAFT
created: 2026-12-12
parent: docs/plans/2026-12-10-level-correction-stage2.md
related: docs/plans/2026-12-09-level-correction-alignment.md
---

# Level correction: a time-linear shape (`linear_time`)

Design only. Not READY; no agent implements it until the orchestrator sets READY after an
independent review. It answers Stage 2 owner answer 5 (the head hydrologist wants a
correction that drifts over time, e.g. +1.9 cm at the start of a period to +4.1 cm at the
end). The change touches SECURITY DEFINER functions and the live capture guard, so its
implementation needs independent Claude AND Codex patch reviews and the owner approves the
PR (same rule as M6a).

## Owner decisions (2026-12-12, fixed, recorded verbatim)

1. `linear_time` = the offset is interpolated linearly from `offset_m` at `valid_from` to
   `offset_end_m` at `valid_to`. An end date is REQUIRED (open-ended refused). Nothing is
   applied outside the period (half-open as today); no hold after `valid_to`.
2. Ending a time-linear record early is NOT allowed: end the wrong entry and add a new one
   (same rule as owner answer 9, no single-reading fix).
3. `linear_time` is a pure time shift: no pivot, no slope, no stage range; still clamped at
   +-1 m.
4. `basis` (`surveyed_datum` / `estimated_from_pairs`) describes the evidence, NOT the
   shape: any shape may be surveyed or estimated. A surveyed LEVEL-DEPENDENT correction must
   state the stage range its measurements cover (`range_min`/`range_max` required); surveyed
   constant and surveyed `linear_time` have no stage range. `survey_date` stays one date
   (the main measurement); details go in the reason text. This reworks
   `ck_level_corrections_survey` and `_range`. The table has no rows in use, and nothing
   live uses corrections until M6b.

## Current state (origin/main 12dc95805, checked 2026-12-12)

Naming hazard: the existing method `linear` is linear in STAGE (slope times distance from a
pivot). The new method is `linear_time`. `linear` is not renamed (frozen evidence, API and
CLI already say `linear`).

- `alembic/versions/0104_level_corrections.py`: table; `ck_level_corrections_method`
  `IN ('constant','linear')` (line 135); `_finite` (138); `_bounds` (150);
  `_shape` (152); `_interval` (155); `_range` (157: estimated needs range and
  fit period, surveyed needs no range); `_survey` (162: surveyed only with `method =
  'constant'`); `_ended` requires `valid_to` when ended. The operator update guard
  (`operator_guard_level_correction_row`, line 49) allows an end only when `OLD.valid_to IS NULL`,
  so a record that always has a `valid_to` can never be ended by the operator already
  (decision 2 needs no new trigger, only a test and a clear store/CLI message).
- `alembic/versions/0108_level_correction_evidence.py`: `_KEYS` = 11 fields (line 47);
  `level_correction_validate(d, raw, station, at, ref, curve_id)` requires exactly 11 keys,
  also in the raw text (the count `<> 11` appears twice, lines 89-90), `method IN
  ('constant','linear')` (93), slope/offset bounds, 1e-12 slope floor, 1e6 m caps,
  method rules (~110-114), validity covering `at` (121), effective offset equals the
  reference frame; `level_correction_apply(level float8, lc jsonb)` (two arguments, no
  time); `_PATCHES` text-patch the stored definitions of `native_rating_capture_guard()`
  (calls validate only), `forecast_rating_input_history(uuid)` (calls validate and
  `level_correction_apply(adjusted_level, d->'level_correction')`; sample time is
  `r.timestamp`) and `provisional_discharge_insert()` (validate with `o.timestamp`; two
  `level_correction_apply(o.value + transform, d->'level_correction')` range checks).
  Grants: no PUBLIC EXECUTE, `sapphire_worker` only. Downgrade refuses while any evidence
  row carries the key.
- `src/sapphire_flow/db/metadata.py`: `level_corrections` table 4075; method CHECK 4132;
  finite/bounds/shape/range/survey 4140-4180.
- `src/sapphire_flow/types/level_correction.py`: `CorrectionMethod` 26; `_residual` 59-78
  (no time argument); `LevelCorrection` 81-171 (`__post_init__` 109-157, survey rule
  128-132 forces constant, `residual_at(stage_m)` 163); `FrozenLevelCorrection` 209-
  (`_EVIDENCE_FIELDS` 192-206, `__post_init__` 228-, shape rule ~250-253, `residual_at`,
  `to_evidence`, `from_evidence` rejects any method but constant/linear);
  `apply_level_correction` and `remove_level_correction` (inverse by bisection, already
  receive `at`) call `residual_at(stage)`.
- `src/sapphire_flow/services/level_correction_apply.py`: `correct_frame_level` 52-95
  (covers `at`, station, curve validity, freeze, apply); `frozen_correction_from_content`
  98-105. `services/rating_derived.py:178-212, 254-256` is the only live caller (passes no
  record until M6b).
- Store `store/level_correction_store.py:30-45` (row to record) and the insert at 98-104
  (takes every table column the record has by name, so a new column needs a record field).
  CLI `cli/level_corrections.py:62-65,150-154` (`--method` choices come from
  `get_args(CorrectionMethod)`, so a new method appears there automatically).
  API `api/level_correction_records.py:10-40` (`method: Literal["constant","linear"]`,
  read route only) and the committed contract `docs/api/level-correction-openapi.json`
  (`tools/generate_level_correction_contract.py`, drift-tested).
- `services/level_correction_diagnosis.py:186,210,311` use `CorrectionMethod` for the
  stage-based candidates and the suggestion's `recommended`.
- Migration head is 0109 (`0109_gauge_link.py`); open PRs #787 and #788 add no migration.

## Minimal design

### Residual

For a `linear_time` record, at measurement instant `at` with `valid_from <= at < valid_to`:

    t = (at - valid_from) / (valid_to - valid_from)        # seconds, 0 <= t < 1
    residual = clamp(offset_m + (offset_end_m - offset_m) * t, -1, +1)

Independent of stage: no range flag (always WITHIN), the inverse (`remove_level_correction`)
is exact by the same bisection. Outside the period nothing is applied (the existing
`covers`). Both end points satisfy `|.| <= 1`, so the clamp is a safety net.

### Stored row (migration 0110)

- New column `offset_end_m double precision NULL`.
- `ck_level_corrections_method`: add `'linear_time'`.
- `_finite` adds `offset_end_m`; `_bounds` adds `offset_end_m IS NULL OR abs(offset_end_m)
  <= 1.0`.
- `_shape`: `constant` (slope 0, pivot NULL, `offset_end_m` NULL) OR `linear` (pivot NOT
  NULL, `offset_end_m` NULL) OR `linear_time` (slope 0, pivot NULL, range NULL,
  `offset_end_m` NOT NULL, `valid_to` NOT NULL).
- `_range` (rework, decision 4): `linear_time` has no range (both NULL) for either basis;
  `linear` requires `range_min <= range_max` for either basis; `constant` keeps today's
  rules (estimated: range required; surveyed: none). Estimated rows of any shape still need
  a fit period (`fit_start < fit_end`); surveyed rows need none.
- `_survey` (rework): `surveyed_datum` needs `surveyed_by` (non-blank) and `survey_date`
  for any method (the `method = 'constant'` clause goes); `estimated_from_pairs` has both
  NULL.
- Old rows (constant/linear, `offset_end_m` NULL) satisfy the new CHECKs unchanged; the
  swap is DROP CONSTRAINT and ADD CONSTRAINT for the five CHECKs in one transaction under
  `LOCK TABLE ... ACCESS EXCLUSIVE` with the 0104 bounded `lock_timeout`.
- Operator guard triggers need no change (insert guard checks tenant, overlap, READ
  COMMITTED; the update guard already refuses ending a record that has a `valid_to`).
  The overlap check and the unique open index are unaffected (a `linear_time` row is never
  open-ended).

### Python

- `CorrectionMethod = Literal["constant","linear","linear_time"]`. A narrower alias
  `StageCorrectionMethod = Literal["constant","linear"]` types the diagnosis/suggestion
  candidates (`level_correction_diagnosis.py:186,210,311`) so the suggestion contract does
  not change.
- `LevelCorrection` gets `offset_end_m: float | None = None`. `__post_init__`: finite and
  bounded `offset_end_m`; per-method shape and basis rules mirror the CHECKs above
  (replace lines 122-143: the survey rule no longer forces constant; range required for
  `linear` always, forbidden for `linear_time`, estimated constant as today);
  `linear_time` requires `valid_to`, slope 0, no pivot.
- `_residual(...)` gains `at`, `valid_from`, `valid_to`, `offset_end_m`; for `linear_time`
  it returns `(interpolated clamped, RangeFlag.WITHIN)` without touching stage. Both
  `residual_at(stage_m, at)` methods pass the new inputs; the two callers in
  `apply_level_correction` / `remove_level_correction` already hold `at`.
- `FrozenLevelCorrection` gets `offset_end_m` (default None) and the same shape rules plus
  the conversion-limit rules (no slope, so the 1e-12 floor and 1e6 m caps do not apply to
  it). `to_evidence()` emits the key `offset_end_m` ONLY when the method is `linear_time`;
  `from_evidence()` accepts exactly 11 fields for `constant`/`linear` and exactly 12 for
  `linear_time`, so every existing frozen row and its fingerprint stay byte-identical
  (the `correction=None` path writes no key either).
- `correct_frame_level` is unchanged except it reaches the new residual through
  `apply_level_correction`; `freeze()` copies `offset_end_m`.
- `LevelCorrectionRecord` (API read model) gets `offset_end_m: float | None` and the wider
  `method` Literal; store `_record()` maps the column; the store insert needs no code
  change (it iterates columns by name) but is covered by a test.
- CLI: `--offset-end-m` (float) added in M-T1 because `--method` already widens by itself;
  without it `linear_time` would only fail inside the dataclass. Write routes and the
  screen stay out of this step.

### SQL (migration 0110, same migration as the column)

- `level_correction_validate(...)` (same signature, `CREATE OR REPLACE` keeps owner and
  grants; the grant statements are repeated defensively and tested). New rules: `method IN
  ('constant','linear','linear_time')`; key count 11 for constant/linear and 12 for
  `linear_time`, in the jsonb AND in the raw text (two `json_object_keys` counts); for
  `linear_time`: `offset_end_m` a number within +-1, `slope = 0`, `pivot_stage_m`,
  `range_min_m`, `range_max_m` all JSON null, `valid_to` NOT null, `valid_from < valid_to`;
  for the other methods `offset_end_m` absent. Everything else (validity covering `at`,
  curve validity, station, effective offset frame, time regex) stays. The method and key
  count rules are the only strict-field change.
- `level_correction_apply` becomes `(level float8, lc jsonb, at timestamptz)`:
  `linear_time` returns `level + clamp(offset_m + (offset_end_m - offset_m) * t, -1, 1)`
  with `t = extract(epoch from at - valid_from) / extract(epoch from valid_to -
  valid_from)` read from `lc`; any missing or mistyped field, `valid_to` null, or `at`
  outside `[valid_from, valid_to)` returns NULL (a refusal, as the function already does for
  malformed input; evidence validation has already refused it at store time, so NULL only
  guards a hand-edited row). The `constant`/`linear` branches are textually unchanged, so
  their results are bit-identical. NULL `lc` still returns `level` (no correction).
- Callers: the old two-argument function is dropped after its two callers move. Method:
  `_patch`-style text replacement, exactly as 0108 (assert one unique match, re-execute the
  stored definition so SECURITY DEFINER, `search_path`, `TimeZone`, owner and grants are
  kept): `forecast_rating_input_history(uuid)`: `adjusted_level, d->'level_correction')` ->
  `adjusted_level, d->'level_correction', r.timestamp)`;
  `provisional_discharge_insert()`: both `d->'level_correction') >=` / `<=` ->
  `d->'level_correction', o.timestamp) >=` / `<=`. `native_rating_capture_guard()` calls
  only validate (already passes `NEW.timestamp`), so it needs no text patch; validate
  changes by replacement.
- Downgrade: refuse while any `level_corrections` row has `method = 'linear_time'` or a
  non-NULL `offset_end_m`, any `surveyed_datum` row is not constant, or any evidence row
  (`rating_derived_discharge`, `provisional_discharges`) carries `"method":"linear_time"`
  (same lock-then-check as 0108); then restore the old validate and apply bodies (kept
  verbatim in the migration), reverse the call-site patches in reverse order, restore the
  five CHECKs, drop the column. Upgrade checks nothing special: the table has no use yet.

## Milestones

### M-T1. Stored shape, Python apply, SQL parity, evidence, tests, docs (one PR)

In: migration 0110 (above) and `db/metadata.py` mirror; types and `_residual`;
`FrozenLevelCorrection` evidence (11/12 fields); SQL validate/apply and the two caller
patches; store/record mapping; API read model field and widened Literal; `--offset-end-m`
CLI flag; contract regeneration; tests; docs (below). Out: write route, screen, suggestion,
activation, any live use (all stay with M2-write / M6b), removal or rename of `linear`.

Exit gate: full suite; integration tests on the real PostGIS container; independent Claude
AND Codex patch reviews (SECURITY DEFINER touched); owner PR approval; version bump.

### Later (not READY, not in M-T1)

- M-T2 write route and screen with M2-write: the form asks for start offset, end offset and
  a REQUIRED end date; "end early" is not offered for a time-linear record (decision 2).
- M-T3 suggestion: stays as is; a time drift lands in `consistent_sign_unstable_size` and
  proposes nothing. A time-drift proposer needs its own plan and owner call.
- M6b: nothing special for the shape beyond reading the 12-field evidence (the seam already
  freezes and replays it).

## Tests

All first-fail tests must fail for the reason the change exists (red-first).

1. Python residual: endpoints exact (`t=0` gives `offset_m`; one microsecond before
   `valid_to` is near `offset_end_m`), midpoint, descending drift, sign change across zero,
   clamp at +-1 (call `_residual` directly with an over-range pair), outside the period unchanged (`covers`), inverse round-trip
   `remove_level_correction(apply(x)) == x` for `linear_time`.
2. `__post_init__`: open-ended `linear_time` refused; slope, pivot or range given refused;
   `offset_end_m` on `constant`/`linear` refused; missing `offset_end_m` refused;
   non-finite and `|offset_end_m| > 1` refused; surveyed `linear` without range refused,
   surveyed `linear` with range accepted, surveyed `constant`/`linear_time` with a range
   refused, surveyed `linear_time` accepted; estimated `linear_time` needs a fit period.
3. CHECK tests (real DB): every rule above, one failing insert per CHECK, the old rows still
   insert; operator update that tries to end a `linear_time` record is refused by the
   existing guard (decision 2); end via store/CLI gives the clear message.
4. Python-versus-SQL parity for the three callers (property test over a fixed seed grid of
   stage, offset pair, period, instant): capture guard validate accepts/refuses exactly as
   `from_evidence`; 0095 history reader recomputes the same corrected level as
   `apply_level_correction` (tolerance 1e-12 m, same expression order); the 0073 provisional
   trigger range check agrees at the boundary of the rating range. Also `constant`/`linear`
   remain bit-identical against values pinned before the migration.
5. Evidence strictness: 11-field `constant`/`linear` evidence still valid; 12-field
   `linear_time` valid; `linear_time` with 11 fields, `constant` with 12, a duplicate
   `offset_end_m` key in the raw text, a string number, NaN text, `valid_to` null, nonzero
   slope or non-null pivot/range with `linear_time`, `at` outside the period: all refused.
6. Golden: `correction=None` evidence content and fingerprint byte-identical to main;
   a frozen pre-change `constant` and `linear` row (stored fixtures) still read by the
   history reader and `frozen_correction_from_content`.
7. Slope floor and the 1e6 m cap still hold for `linear` after the change; `linear_time` is
   not subject to them (no slope, no pivot).
8. Migration: upgrade from 0109 with rows of the old shapes; downgrade clean when no
   `linear_time` data; downgrade refuses with a `linear_time` row, with non-NULL
   `offset_end_m`, with a surveyed `linear` row, and with `linear_time` evidence in either
   evidence table; protected-function definitions after upgrade-downgrade equal their
   pre-upgrade text; grants (no PUBLIC EXECUTE, worker only) asserted.
9. Contract: regenerated `docs/api/level-correction-openapi.json` shows `offset_end_m` and
   the wider method enum; drift test passes; read-only route-matrix pin unchanged.

## Documentation (same PR)

`docs/spec/database-schema.md` (1740 block: shapes, new column, reworked survey and range
rules, downgrade), `docs/spec/types-and-protocols.md` (type fields, evidence 11/12 rule),
`docs/touchpoint-maps.md` (level-correction row: SQL functions, three callers),
`docs/plans/2026-12-10-level-correction-stage2.md` (owner answer 5 points here; M6a note
that the evidence is 12 fields for `linear_time`), `docs/plans/README.md` index line.

## Risks

- SECURITY DEFINER text patching: a second round of fragment replacement on stored function
  bodies. Mitigation: unique-match assertion, definition re-execution (preserves
  attributes), pre/post definition-equality test, both reviewers.
- Python and SQL interpolation diverge by float rounding at the period ends. Mitigation:
  same expression order, epoch seconds as float8 on both sides, tolerance test, and clamp
  keeps the result inside +-1 either way.
- Evidence format split (11 vs 12 fields) is a permanent convention. Chosen so no existing
  frozen row or fingerprint changes; the cost is a method-dependent key count that every
  reader of the evidence must know (validate, `from_evidence`, tests).
- The word "linear" is now ambiguous (stage vs time). Documented in the types and schema
  docs; no rename, because frozen evidence stores it.
- Reworking `_range` and `_survey` loosens CHECKs for surveyed rows. Safe only because no
  rows are in use; the downgrade refuses if a surveyed non-constant row exists.
- Sign-in and the write side are not built; nothing here can create a record from the
  screen, and nothing applies a record live before M6b.

## Migration number plan

0110 (head is 0109). Re-run `gh pr list` and `git branch -r` at implementation start; if
another migration landed, take the next free number and re-point `down_revision`. One
migration, one PR; 0108 and 0104 are not edited.

## Contract impact

Committed OpenAPI slice changes (additive: `offset_end_m` nullable, `method` enum gains
`linear_time`); regenerate with `tools/generate_level_correction_contract.py`. No new route,
no change to the suggestion or diagnosis payloads (they keep the two stage-based methods).
Evidence JSON gains one optional key for `linear_time` only; readers outside this repo of
the evidence content: none known (re-check `rg level_correction` in `flows/` and `scripts/`
before implementing).

## Questions for the owner

None open. All four shape decisions are fixed above.
