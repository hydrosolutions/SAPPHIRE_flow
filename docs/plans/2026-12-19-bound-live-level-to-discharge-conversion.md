---
status: DRAFT
created: 2026-12-19
parent: docs/plans/2026-12-19-level-correction-forecast-level.md
scope: Stub only. Not started. What the live level-to-discharge conversion does above and below the rating table, and whether it needs a bound or a label.
---

# Bound the live level-to-discharge conversion (stub)

Not started. This stub exists so the follow-up is not forgotten (tracked in the parent plan, "Tracked follow-ups"). Owner decision 2026-12-19: this is a separate, later plan and a known limit for now.

## Problem

Three code paths convert a measured level to discharge, and they behave differently outside the table:

- Live input derivation (the model input): `services/rating_derived.py:195` calls `convert_provisional_level`, which extends the end segment linearly with NO distance limit, linear tables only, and adds the warning `extrapolated_above` or `extrapolated_below` (`services/rating_conversion.py:200-226`).
- Provisional discharge writer: `services/provisional_discharge.py:141-145` uses the strict converter and REJECTS an out-of-range level ("level is outside curve range").
- Offline derivation used when loading historical observations: `services/station_rating.py:183` clamps at the table ends and counts below/above.

Project notes describe an extrapolation bound (above the table top, below a fraction of the bottom discharge) but no such bound exists in `src/` (grep clean). The new back-transformation (discharge to level) has a configurable limit; the forward direction that feeds the model has none, so the two directions are not symmetric.

## Options

1. Leave as is, label only: keep today's numbers, make every extrapolated input value visibly flagged end to end (input, forecast page).
2. Bound the live path with the same configurable limits as the back-transformation (changes today's model input for readings beyond the limit).
3. Make the three paths agree (one policy), then bound it.

## Open decision for the partner agency

What should the model input do when the measured level is above (or below) the table: keep extrapolating, stop at a limit, or reject? Does the model input get a label or a bound? The agency also has its own extrapolation methods; its tables may already contain extrapolated rows (parent plan, question 15).

## Trigger

After the Phase 1 level display has been evaluated by the partner agency, or earlier if an extrapolated input is seen to drive a forecast. Not started; needs the agency's answer first.
