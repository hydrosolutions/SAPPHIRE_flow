---
status: READY
ready_scope: M-T1 only (stored shape, Python apply, SQL parity incl. grants and bootstrap-roles, 12th evidence field for linear_time, tests, docs). Write routes, suggestion, UI are NOT READY. Implementation needs independent Claude AND Codex patch reviews (SECURITY DEFINER functions) and owner PR approval. READY set by orchestrator 2026-12-12 after two independent Claude reviews.
created: 2026-12-12
parent: docs/plans/2026-12-10-level-correction-stage2.md
related: docs/plans/2026-12-09-level-correction-alignment.md
---

# Level correction: a time-linear shape (`linear_time`)

Design. READY scope is M-T1 only (front matter); no agent implements the later items until the orchestrator sets READY after an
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
   +-1 m. (Superseded by M2d, migration 0114: the clamp is +-4 m, the record limit.)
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

    t = (at - valid_from) / (valid_to - valid_from)        # float8 total_seconds() exactly as pinned under Tests; 0 <= t < 1
    residual = clamp(offset_m + (offset_end_m - offset_m) * t, -4, +4)    # was -1, +1 until M2d

Independent of stage: no range flag (always WITHIN), the inverse (`remove_level_correction`)
is exact by the same bisection. Outside the period nothing is applied (the existing
`covers`). Both end points satisfy `|.| <= 4` (was 1 until M2c/M2d), so the clamp is a safety net.

### Stored row (migration 0110)

- New column `offset_end_m double precision NULL`.
- `ck_level_corrections_method`: add `'linear_time'`.
- `_finite` adds `offset_end_m`; `_bounds` adds `offset_end_m IS NULL OR abs(offset_end_m)
  <= 1.0`.
- `_shape`, `_range`, `_survey` are rewritten to the CHECK matrix below (survey: any
  method may be surveyed; range: required for `linear`, NULL for `linear_time`, constant
  as today; fit period for estimated rows only).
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
  sites so their contract does not change: `services/level_correction_diagnosis.py:186,210,
  311,394`, `services/level_correction_suggestion.py:44,202`, `api/level_correction_
  diagnosis.py:92,115`, `api/level_correction_suggestion.py:45`.
- `LevelCorrection` gets `offset_end_m: float | None = None`; `__post_init__` is restructured
  around the CHECK matrix (replaces lines 122-143).
- `_residual(...)` gains `at`, `valid_from`, `valid_to`, `offset_end_m`; for `linear_time`
  it returns `(interpolated clamped, RangeFlag.WITHIN)` without touching stage. Both
  `residual_at(stage_m, at)` methods pass the new inputs; the two callers in
  `apply_level_correction` / `remove_level_correction` already hold `at`.
- `FrozenLevelCorrection` gets `offset_end_m` (default None), same matrix rules; the 1e-12
  slope floor and 1e6 m caps do not apply to `linear_time` (no slope or pivot).
  `to_evidence()` emits `offset_end_m` ONLY for `linear_time`; `from_evidence()` accepts
  exactly 11 fields for `constant`/`linear` and exactly 12 for `linear_time`, so existing
  frozen rows and fingerprints stay byte-identical.
- `correct_frame_level` is unchanged except it reaches the new residual through
  `apply_level_correction`; `freeze()` copies `offset_end_m`.
- `LevelCorrectionRecord` (API read model) gets `offset_end_m: float | None` and the wider
  `method` Literal; store `_record()` maps the column; the store insert needs no code
  change (it iterates columns by name) but is covered by a test.
- CLI: `--offset-end-m` (float) added in M-T1 because `--method` already widens by itself;
  without it `linear_time` would only fail inside the dataclass. Write routes and the
  screen stay out of this step.

### SQL (migration 0110, same migration as the column)

- `level_correction_validate(...)`: same signature, `CREATE OR REPLACE` (keeps owner and
  grants). The 0108 method `CASE` has `ELSE` meaning linear (0108:110-114); it becomes three
  explicit branches: `constant` (slope 0, pivot null), `linear` (pivot and range_min not
  null), `linear_time` (slope 0, `pivot_stage_m`, `range_min_m`, `range_max_m` all JSON null,
  `valid_to` not null, `valid_from < valid_to`, `offset_end_m` a number within +-4 since M2c, +-1 when this plan shipped);
  anything else refused. Method list `('constant','linear','linear_time')` (0108:93). The
  key count `<> 11` (0108:89-90) becomes `CASE lc->>'method' WHEN 'linear_time' THEN 12 ELSE
  11 END` in BOTH the jsonb and the raw-text count, and the `?&` required-key list also
  requires `offset_end_m` for `linear_time` (and forbids it otherwise, via the count). Validity
  covering `at`, curve validity, station, effective offset frame and time regex stay.
- `level_correction_apply(level float8, lc jsonb, at timestamptz)` is a NEW object, so it
  starts with PUBLIC EXECUTE: the migration does `REVOKE ALL ... FROM PUBLIC` and `GRANT
  EXECUTE ... TO sapphire_worker` for `(float8,jsonb,timestamptz)` (as 0108 `_GRANTS`).
  It is `STABLE` (not IMMUTABLE: it reads time inputs). `linear_time` returns `level +
  clamp(offset_m + (offset_end_m - offset_m) * t, -4, 4)` (-1, 1 until M2d) with
  `t = (extract(epoch FROM at - valid_from)::float8) / (extract(epoch FROM valid_to -
  valid_from)::float8)`; missing or mistyped field, null `valid_to`, or `at` outside
  `[valid_from, valid_to)` gives NULL (a refusal; validation has already refused such
  evidence at store time, so NULL only guards a hand-edited row). The `constant`/`linear`
  branches are textually unchanged (bit-identical). NULL `lc` returns `level`.
- Callers (0108 `_patch` style: unique-match assertion on the stored definition, re-execute,
  so SECURITY DEFINER, `search_path`, owner, grants are kept): `forecast_rating_input_history
  (uuid)`: `adjusted_level, d->'level_correction')` -> `adjusted_level,
  d->'level_correction', r.timestamp)`; `provisional_discharge_insert()`: both `d->'level_
  correction') >=` / `<=` -> `d->'level_correction', o.timestamp) >=` / `<=`.
  `native_rating_capture_guard()` only calls validate (already passes `NEW.timestamp`), so no
  text patch.
- Upgrade order: take the 0108 lock (`LOCK TABLE rating_derived_discharge,
  provisional_discharges IN SHARE ROW EXCLUSIVE MODE`), create the new apply and its grants,
  replace validate, patch the two callers, then DROP the old two-argument apply.
- `docker/bootstrap-roles.sql:726-731` re-narrows grants after a `--no-acl` restore and tests
  `to_regprocedure('public.level_correction_apply(float8,jsonb)')`: with the new signature
  that test returns NULL and silently skips the REVOKE/GRANT. Update both the guard and the
  function list to `(float8,jsonb,timestamptz)`.
- Downgrade: `LOCK TABLE level_corrections, rating_derived_discharge, provisional_discharges
  IN ACCESS EXCLUSIVE MODE`, then FIRST refuse (before any restore) while any
  `level_corrections` row has `method = 'linear_time'` or non-NULL `offset_end_m`, a
  `surveyed_datum` row is not constant, or any evidence row carries `"method":"linear_time"`.
  Then recreate the old two-argument apply and its grants, restore the old validate body
  (kept verbatim in the migration), reverse the caller patches, drop the new apply, restore
  the five CHECKs, drop the column.

### CHECK matrix (method x basis; everything else invalid)

| method / basis | stage range | fit period | surveyed_by + survey_date | `offset_end_m` |
|---|---|---|---|---|
| constant / estimated | required | required | none | NULL |
| constant / surveyed | none | not required | required | NULL |
| linear / estimated | required | required | none | NULL |
| linear / surveyed | required | not required | required | NULL |
| linear_time / estimated | NULL | required | none | required, `valid_to` required |
| linear_time / surveyed | NULL | not required | required | required, `valid_to` required |

`FrozenLevelCorrection.__post_init__` (types:249-255) is restructured around this matrix,
not patched (the `elif self.method != "linear"` branch cannot stay); `offset_end_m` is
non-None only for `linear_time`.

## Milestones

### M-T1. Stored shape, Python apply, SQL parity, evidence, tests, docs (one PR)

In: migration 0110 (above), `docker/bootstrap-roles.sql:726-731` and `db/metadata.py` mirror;
tests/integration signature updates (`db/test_native_rating_roles.py:72`,
`db/test_migration_0108_level_correction_evidence.py:202`,
`store/test_level_correction_evidence.py:307`); types and `_residual`;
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

Red-first: each must fail for the reason the change exists.

1. Python residual and `__post_init__`: endpoints, midpoint, descending and sign-changing
   drift, clamp (call `_residual` directly), unchanged outside the period, inverse
   round-trip; every matrix rule (open-ended, slope/pivot/range given, `offset_end_m` on the
   wrong method, non-finite or `> 1`, surveyed `linear` with/without range).
2. CHECK tests on the real DB: one failing insert per CHECK and per matrix row, old shapes
   still insert, the operator update that tries to end a `linear_time` record is refused
   (decision 2); store/CLI end gives a clear message.
3. Parity for the three callers over a seeded grid: validate accepts/refuses exactly as
   `from_evidence`; the history reader and the provisional trigger recompute the corrected
   level as `apply_level_correction` does (1e-12 m). Pinned expressions: SQL as above;
   Python `(at - valid_from).total_seconds() / (valid_to - valid_from).total_seconds()`
   (NOT timedelta/timedelta); `offset_m + (offset_end_m - offset_m) * t` in the same order
   on both sides. `constant`/`linear` values pinned bit-identical to pre-migration.
4. Evidence strictness: 11-field `constant`/`linear` valid; 12-field `linear_time` valid;
   refused: `linear_time` with 11 fields, `constant` with 12, a 12-key `linear_time`
   document with an extra key but no `offset_end_m`, a duplicate `offset_end_m` in the raw
   text, string/NaN numbers, `valid_to` null, nonzero slope or non-null pivot/range, `at`
   outside the period, an unknown method.
5. Golden: `correction=None` content and fingerprint byte-identical; stored pre-change
   `constant` and `linear` rows still read by the history reader and
   `frozen_correction_from_content`; slope floor and 1e6 m caps still hold for `linear`.
6. Migration: upgrade from 0109 with old rows; downgrade clean without `linear_time` data,
   refuses on each condition above (checked before any restore); protected-function
   definitions equal pre-upgrade after a round trip; grants (no PUBLIC EXECUTE, worker only)
   for the new apply signature, including after the `bootstrap-roles.sql` re-narrowing.
7. Contract: regenerated OpenAPI slice drift-tested; route-matrix pin unchanged.

## Documentation (same PR)

`docs/spec/database-schema.md` (1740 block), `docs/spec/types-and-protocols.md`,
`docs/touchpoint-maps.md` (3419-3423: "exactly the 11 fields" becomes 11, or 12 for
`linear_time`; apply signature), `docs/standards/security.md` (1330-1334: new apply signature
and grants), stage 2 plan (owner answer 5 points here), `docs/plans/README.md`.

## Risks, migration number, contract

- SECURITY DEFINER text patching: second round on stored bodies. Mitigation: unique-match
  assertion, re-execution, definition-equality round-trip test, both reviewers.
- Python and SQL interpolation diverge by rounding: pinned expressions above, tolerance
  test, clamp.
- Evidence split (11 vs 12 fields) is a permanent convention, chosen so no existing frozen
  row or fingerprint changes; every evidence reader must know it.
- "linear" is now ambiguous (stage vs time); documented, not renamed (frozen evidence).
- Loosened `_range`/`_survey` is safe only because no rows are in use; downgrade refuses
  surveyed non-constant rows.
- Number 0110 (head 0109, PRs #787/#788 add none); re-run `gh pr list` and `git branch -r`
  at start. 0104 and 0108 are not edited.
- Contract: additive OpenAPI change (`offset_end_m`, `linear_time` in the method enum),
  regenerate with `tools/generate_level_correction_contract.py`; diagnosis and suggestion
  payloads keep the two stage methods; evidence gains one optional key for `linear_time`
  only (re-check `rg level_correction` in `flows/` and `scripts/` for outside readers).

## Questions for the owner

None open. All four shape decisions are fixed above.
